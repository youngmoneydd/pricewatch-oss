"""Тестировщики: их брони работают как обычно, но не видны админам и статистике."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import config  # noqa: E402
from app.browser import Page  # noqa: E402
from app.connectors.browser import BrowserConnector  # noqa: E402
from tests.test_flow import HOTEL_TEXT, OSTROVOK, FlowBase  # noqa: E402

TESTER = 501


class TesterTest(FlowBase):
    def setUp(self):
        old = config.TEST_USER_IDS
        self.addCleanup(setattr, config, "TEST_USER_IDS", old)
        config.TEST_USER_IDS = {TESTER}
        super().setUp()

    def admin_texts(self):
        return [t for c, t, _ in self.tg.sent if c == 1 and isinstance(t, str)]

    def book(self, chat, paid=84600):
        self.msg(chat, OSTROVOK.replace("84 600", f"{paid:,}".replace(",", " ")))
        self.cb(chat, "confirm")

    def test_default_tester_is_seeded(self):
        self.assertIn(TESTER, self.store.testers())

    def test_manual_booking_is_quiet(self):
        n = len(self.admin_texts())
        self.book(TESTER)
        self.assertIn("Тестовая бронь", self.tg.last(TESTER))
        self.assertEqual(len(self.admin_texts()), n)          # ни «новая бронь», ни задания на проверку
        self.msg(1, "/all")
        self.assertEqual(self.tg.last(1), "Пусто")
        self.msg(1, "/pending")
        self.assertEqual(self.tg.last(1), "Активных броней нет.")
        self.msg(1, "/stats")
        self.assertIn("Броней: 0", self.tg.last(1))

    def test_real_client_still_reaches_admins(self):
        self.book(100)
        self.assertTrue(any("Новая бронь" in t for t in self.admin_texts()))
        self.assertTrue(any("Проверь цену" in t or "/price 1" in t for t in self.admin_texts()))

    def test_tester_gets_drop_without_admin(self):
        config.DEFAULT_CONNECTOR = "browser"
        self.addCleanup(setattr, config, "DEFAULT_CONNECTOR", "manual")
        page = HOTEL_TEXT.replace("Гранд Отель Поляна", "Radisson Rosa Khutor") \
            .replace("Делюкс с балконом", "Стандарт с видом на горы").replace("98 500", "79 900")
        self.reg["browser"] = BrowserConnector(self.bot.notify_admins,
                                               fetcher=lambda url, capture_json=False: Page(url=url, text=page))
        n = len(self.admin_texts())
        self.book(TESTER)
        self.assertIn("подешевел на 4 700 ₽", self.tg.last(TESTER))
        self.assertEqual(len(self.admin_texts()), n)

    def test_owner_manages_testers(self):
        self.msg(1, "/addtester 555")
        self.assertIn(555, self.store.testers())
        self.msg(1, "/testers")
        self.assertIn("555", self.tg.last(1))
        self.msg(1, "/deltester 555")
        self.assertNotIn(555, self.store.testers())
        self.msg(100, "/addtester 100")
        self.assertNotIn(100, self.store.testers())


if __name__ == "__main__":
    unittest.main()
