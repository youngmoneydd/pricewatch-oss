"""Оформление бота: тексты в лимитах Telegram, повторно шлём только изменения."""
import email.parser
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import config, profile  # noqa: E402
from app.storage import Storage  # noqa: E402
from app.telegram import Telegram  # noqa: E402


class RecTG:
    def __init__(self, fail=()):
        self.calls, self.fail = [], set(fail)

    def call(self, method, **params):
        if method in self.fail:
            raise RuntimeError(f"{method}: Bad Request")
        self.calls.append((method, params))
        return True

    def upload(self, method, fields, files):
        return self.call(method, **fields)


class ProfileTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.store = Storage(os.path.join(self.dir, "t.db"))
        self.admins = config.ADMIN_IDS
        config.ADMIN_IDS = {1}

    def tearDown(self):
        config.ADMIN_IDS = self.admins
        shutil.rmtree(self.dir)

    def test_limits(self):
        self.assertLessEqual(len(profile.NAME), 64)
        self.assertLessEqual(len(profile.description()), 512)
        self.assertLessEqual(len(profile.SHORT_DESCRIPTION), 120)
        for cmd, desc in profile.ADMIN_COMMANDS:
            self.assertRegex(cmd, r"^[a-z0-9_]{1,32}$")
            self.assertTrue(3 <= len(desc) <= 256)
        self.assertTrue(profile.AVATAR.exists())

    def test_only_changes_are_sent(self):
        tg = RecTG()
        profile.sync(tg, self.store)
        methods = [m for m, _ in tg.calls]
        self.assertEqual(methods, ["setMyName", "setMyDescription", "setMyShortDescription",
                                   "setMyCommands", "setChatMenuButton", "setMyCommands", "setMyProfilePhoto"])
        self.assertEqual(tg.calls[4][1]["menu_button"], {"type": "commands"})   # мини-приложение не настроено
        self.assertEqual(tg.calls[5][1]["scope"], {"type": "chat", "chat_id": 1})

        tg = RecTG()
        profile.sync(tg, self.store)
        self.assertEqual(tg.calls, [])

        with mock.patch.object(profile, "SHORT_DESCRIPTION", "Другой текст"):
            profile.sync(tg, self.store)
        self.assertEqual([m for m, _ in tg.calls], ["setMyShortDescription"])

    def test_failure_is_retried_next_time(self):
        profile.sync(RecTG(fail={"setMyProfilePhoto"}), self.store)
        tg = RecTG()
        profile.sync(tg, self.store)
        self.assertEqual([m for m, _ in tg.calls], ["setMyProfilePhoto"])


class ReportTest(unittest.TestCase):
    def test_report(self):
        class TG:
            def call(self, method, **p):
                return {"getMe": {"id": 5, "username": "pw_bot"}, "getMyName": {"name": "Price Watch"},
                        "getMyShortDescription": {"short_description": ""},
                        "getMyDescription": {"description": "x"}, "getMyCommands": [{"command": "list"}],
                        "getUserProfilePhotos": {"total_count": 1}}[method]
        text = profile.report(TG())
        self.assertIn("@pw_bot", text)
        self.assertIn("Имя: Price Watch", text)
        self.assertIn("Коротко: — пусто —", text)
        self.assertIn("Меню: /list", text)


class UploadTest(unittest.TestCase):
    def test_multipart(self):
        sent = {}

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                pass

            def read(self):
                return b'{"ok": true, "result": true}'

        def fake_urlopen(req, timeout):
            sent["url"], sent["body"], sent["ct"] = req.full_url, req.data, req.headers["Content-type"]
            return Resp()

        tg = Telegram("T", api_url="https://api.example")
        with mock.patch("urllib.request.urlopen", fake_urlopen):
            tg.upload("setMyProfilePhoto", {"photo": {"type": "static", "photo": "attach://avatar"}},
                      {"avatar": ("avatar.jpg", b"\xff\xd8JPEG")})
        self.assertEqual(sent["url"], "https://api.example/botT/setMyProfilePhoto")
        msg = email.parser.BytesParser().parsebytes(b"Content-Type: " + sent["ct"].encode() + b"\r\n\r\n" + sent["body"])
        parts = {p.get_param("name", header="content-disposition"): p for p in msg.get_payload()}
        self.assertEqual(json.loads(parts["photo"].get_payload()), {"type": "static", "photo": "attach://avatar"})
        self.assertEqual(parts["avatar"].get_payload(decode=True), b"\xff\xd8JPEG")


class MenuButtonTest(unittest.TestCase):
    def test_webapp_menu_button(self):
        from unittest import mock
        with mock.patch.object(config, "WEBAPP_URL", "https://example.invalid"):
            self.assertEqual(profile._menu_button(), {"type": "web_app", "text": "Мои брони",
                                                      "web_app": {"url": "https://example.invalid"}})


if __name__ == "__main__":
    unittest.main()
