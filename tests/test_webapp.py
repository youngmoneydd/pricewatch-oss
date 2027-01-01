"""Мини-приложение: подпись Telegram, API, удаление броней в боте. python -m unittest tests.test_webapp"""
import hashlib
import hmac
import json
import os
import sys
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import config, webapp  # noqa: E402
from tests.test_flow import OSTROVOK, FlowBase  # noqa: E402

TOKEN = "123456:TEST"


def init_data(user_id, token=TOKEN, auth_date=None):
    """Строка initData, подписанная так же, как её подписывает Telegram."""
    fields = {"auth_date": str(auth_date or int(time.time())), "query_id": "AAH",
              "user": json.dumps({"id": user_id, "first_name": "Тест"}, ensure_ascii=False)}
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urllib.parse.urlencode(fields)


class InitDataTest(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(webapp.verify_init_data(init_data(42), TOKEN)["id"], 42)

    def test_tampered_or_foreign_or_old(self):
        good = init_data(42)
        self.assertIsNone(webapp.verify_init_data(good.replace("%22id%22%3A+42", "%22id%22%3A+43"), TOKEN))
        self.assertIsNone(webapp.verify_init_data(good, "999:OTHER"))                    # подписано другим ботом
        self.assertIsNone(webapp.verify_init_data(init_data(42, auth_date=int(time.time()) - 3 * 86400), TOKEN))
        self.assertIsNone(webapp.verify_init_data("", TOKEN))
        self.assertIsNone(webapp.verify_init_data("garbage", TOKEN))


class ApiTest(FlowBase):
    def setUp(self):
        super().setUp()
        self._token = config.BOT_TOKEN
        config.BOT_TOKEN = TOKEN
        self.addCleanup(setattr, config, "BOT_TOKEN", self._token)
        self.srv = webapp.serve(self.store, port=0)
        self.addCleanup(self.srv.shutdown)
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.msg(100, OSTROVOK)                       # бронь №1 — клиента 100
        self.cb(100, "confirm")
        self.msg(200, OSTROVOK.replace("Radisson Rosa Khutor", "Чужой отель"))  # №2 — другого человека
        self.cb(200, "confirm")

    def call(self, path, body=None, user=100, auth=True):
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json", **({"X-Telegram-Init-Data": init_data(user)} if auth else {})})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=10) as r:
                return r.status, (json.loads(r.read()) if "json" in r.headers.get("Content-Type", "") else r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def test_needs_telegram_signature(self):
        self.assertEqual(self.call("/api/bookings", auth=False)[0], 401)

    def test_only_own_bookings(self):
        code, j = self.call("/api/bookings")
        self.assertEqual(code, 200)
        self.assertEqual([b["hotel"] for b in j["bookings"]], ["Radisson Rosa Khutor"])
        b = j["bookings"][0]
        self.assertEqual((b["paid"], b["currency"], b["checkin"], b["nights"]), (84600, "RUB", "2026-12-30", 4))
        self.assertIn("dates=30.12.2026-03.01.2027", b["link"])
        self.assertEqual(b["site"], "ostrovok.ru")

    def test_drop_shows_as_dropped(self):
        self.store.add_check(1, 79000, True, "manual")
        b = self.call("/api/bookings")[1]["bookings"][0]
        self.assertEqual((b["now"], b["status"], b["history"]), (79000, "dropped", [79000]))

    def test_delete_only_own(self):
        code, j = self.call("/api/delete", {"ids": [1, 2]})
        self.assertEqual((code, j["deleted"]), (200, [1]))
        self.assertIsNone(self.store.booking(1))
        self.assertIsNotNone(self.store.booking(2))           # чужую бронь не тронули

    def test_stop_and_resume(self):
        code, j = self.call("/api/status", {"id": 1, "tracking": False})
        self.assertEqual((code, j["booking"]["status"]), (200, "paused"))
        self.assertEqual(self.store.booking(1)["status"], "stopped")
        self.assertEqual(self.call("/api/status", {"id": 1, "tracking": True})[1]["booking"]["status"], "tracking")
        self.assertEqual(self.call("/api/status", {"id": 2, "tracking": False})[0], 404)   # чужая

    def test_bad_input(self):
        self.assertEqual(self.call("/api/delete", {"ids": "1"})[0], 400)
        self.assertEqual(self.call("/api/status", {"id": "1", "tracking": 1})[0], 400)

    def test_static_files(self):
        code, body = self.call("/", auth=False)
        self.assertEqual(code, 200)
        self.assertIn(b"app.js", body)
        self.assertEqual(self.call("/../config.py", auth=False)[0], 404)
        self.assertEqual(self.call("/%2e%2e/config.py", auth=False)[0], 404)


class BotDeleteTest(FlowBase):
    def book(self, chat=100):
        self.msg(chat, OSTROVOK)
        self.cb(chat, "confirm")

    def test_delete_one_with_confirmation(self):
        self.book()
        self.cb(100, "b:1")
        self.assertIn("del:1", self.tg.buttons(100).values())
        self.cb(100, "del:1")
        self.assertIn("Удалить бронь Radisson Rosa Khutor?", self.tg.last(100))
        self.assertIn("Бот ещё следит", self.tg.last(100))
        self.assertIsNotNone(self.store.booking(1))       # пока только спросили
        self.cb(100, "delok:1")
        self.assertIsNone(self.store.booking(1))

    def test_delete_inactive(self):
        self.book()
        self.book()
        self.store.set_status(1, "stopped")
        self.store.set_status(2, "expired")
        self.book()
        self.msg(100, "/list")
        self.assertIn("delinactive", self.tg.buttons(100).values())
        self.cb(100, "delinactive")
        self.assertIn("Удалить 2 неактивные брони?", self.tg.last(100))
        self.cb(100, "delinactiveok")
        self.assertEqual([b["id"] for b in self.store.user_bookings(100, only_active=False)], [3])

    def test_someone_elses_booking(self):
        self.book(100)
        self.cb(200, "delok:1")
        self.assertIsNotNone(self.store.booking(1))


if __name__ == "__main__":
    unittest.main()
