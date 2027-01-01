"""Бесплатные отслеживания и приглашения. python -m unittest tests.test_referral"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import config, referral  # noqa: E402
from tests.test_flow import OSTROVOK, FlowBase  # noqa: E402

FRIEND, ME = 300, 200


class ReferralTest(FlowBase):
    def book(self, chat):
        self.msg(chat, OSTROVOK)
        self.cb(chat, "confirm")

    def test_everyone_starts_with_three(self):
        self.msg(ME, "/start")
        self.assertIn("Бесплатных отслеживаний осталось: 3 из 3", self.tg.last(ME))
        self.book(ME)
        self.assertIn("Бесплатных отслеживаний осталось: 2 из 3", self.tg.last(ME))

    def test_invite_link_and_bonus(self):
        self.store.kv_set("bot_username", "pricewatch_example_bot")
        self.msg(ME, "/invite")
        self.assertIn("https://t.me/pricewatch_example_bot?start=ref200", self.tg.last(ME))
        btn = self.tg.sent[-1][2]["inline_keyboard"][0][0]
        self.assertEqual(btn["text"], "Поделиться ссылкой")
        self.assertTrue(btn["url"].startswith("https://t.me/share/url?url=https%3A%2F%2Ft.me%2Fpricewatch_example_bot%3Fstart%3Dref200"))
        self.msg(FRIEND, "/start ref200")                       # друг пришёл по ссылке
        self.assertEqual(self.store.user(FRIEND)["referrer"], ME)
        self.book(FRIEND)                                       # и поставил бронь на слежение
        self.assertIn("Вам добавлено 3 бесплатных отслеживания", self.tg.last(ME))
        self.assertEqual(referral.quota(self.store, ME)["total"], 6)
        self.book(FRIEND)                                       # вторая бронь друга — бонус не повторяется
        self.assertEqual(referral.quota(self.store, ME)["total"], 6)
        self.msg(ME, "/invite")
        self.assertIn("По вашей ссылке пришло: 1, добавили бронь: 1", self.tg.last(ME))

    def test_no_self_invite_and_no_reinvite_of_existing_user(self):
        self.msg(ME, "/start ref200")
        self.assertIsNone(self.store.user(ME)["referrer"])
        self.msg(FRIEND, "/start")                              # уже пользовался ботом
        self.msg(FRIEND, "/start ref200")
        self.assertIsNone(self.store.user(FRIEND)["referrer"])

    def test_free_for_now(self):
        for _ in range(4):
            self.book(ME)
        self.assertEqual(len(self.store.user_bookings(ME)), 4)          # QUOTA_ENFORCED=0 — не мешаем
        self.assertIn("осталось: 0 из 3", self.tg.last(ME))

    def test_enforced_quota_asks_to_invite(self):
        with mock.patch.object(config, "QUOTA_ENFORCED", 1):
            for _ in range(4):
                self.book(ME)
            self.assertEqual(len(self.store.user_bookings(ME)), 3)
            self.assertIn("Бесплатные отслеживания закончились", self.tg.last(ME))
            self.book(1)                                                 # у админа — без ограничений
            self.book(1); self.book(1); self.book(1)
            self.assertEqual(len(self.store.user_bookings(1)), 4)


if __name__ == "__main__":
    unittest.main()
