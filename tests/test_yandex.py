"""Коннектор API Яндекс Путешествий на поддельных ответах. python -m unittest tests.test_yandex"""
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import config  # noqa: E402
from app.connectors.yandex import YandexTravel, YandexTravelConnector, pick_hotel, pick_offer  # noqa: E402
from tests.test_flow import YANDEX, FlowBase  # noqa: E402

SUGGEST = {"hotels": [
    {"hotel_id": "111", "name": "Азимут Отель Уфа", "description": "Гостиница · Уфа, ул. Ленина, 25"},
    {"hotel_id": "222", "name": "Азимут Отель Казань", "description": "Гостиница · Республика Татарстан, Казань, улица Габдуллы Тукая, 72"},
]}


def offer(price, meal="BB", refund="FULLY_REFUNDABLE", url="https://travel.yandex.ru/book/x"):
    return {"id": "o", "name": "тариф", "price": {"value": price, "currency": "RUB"}, "meal_type": {"id": meal},
            "cancellation": {"refund_type": refund}, "booking_url": url}


OFFERS = {"complete": True, "rooms": [
    {"name": "Стандарт с двуспальной кроватью", "offers": [offer(16900, "RO"), offer(17900), offer(15500, refund="NON_REFUNDABLE")]},
    {"name": "Улучшенный", "offers": [offer(14900)]},
]}


class FakeHTTP:
    """Отвечает как whitelabel.travel.yandex-net.ru; первый запрос цен — ещё не complete (polling)."""

    def __init__(self):
        self.calls = []

    def __call__(self, req, timeout=None):
        self.calls.append(req.full_url)
        if "/hotels/suggest/" in req.full_url:
            body = SUGGEST
        elif sum("/offers/" in c for c in self.calls) == 1:
            body = {"complete": False, "rooms": []}
        else:
            body = OFFERS
        r = mock.MagicMock()
        r.__enter__.return_value.read.return_value = json.dumps(body, ensure_ascii=False).encode()
        assert req.headers["Authorization"] == "OAuth test-token"
        return r


B = {"id": 1, "hotel": "Азимут Отель Казань", "city": "Казань", "address": "ул. Габдуллы Тукая, 72",
     "room": "Стандарт", "meal": "breakfast", "cancel_until": "2026-12-28", "paid_price": 18900,
     "checkin": "2026-12-31", "checkout": "2027-01-02", "guests": 2, "currency": None, "notified_price": None,
     "url": "https://travel.yandex.ru/hotels/kazan/azimut/", "platform": "Яндекс Путешествия"}


class PickTest(unittest.TestCase):
    def test_hotel_by_name_and_city(self):
        self.assertEqual(pick_hotel(SUGGEST["hotels"], B)["hotel_id"], "222")       # не одноимённый в Уфе
        self.assertIsNone(pick_hotel([{"hotel_id": "9", "name": "Другой", "description": "Казань"}], B))

    def test_same_room_meal_and_free_cancel(self):
        price, conf, note, url = pick_offer(OFFERS, B)
        # не 14 900 (другой номер), не 15 500 (невозвратный), не 16 900 (без завтрака)
        self.assertEqual((price, conf), (17900, "high"))
        self.assertEqual(url, "https://travel.yandex.ru/book/x")


class ConnectorTest(FlowBase):
    def setUp(self):
        super().setUp()
        self.http = FakeHTTP()
        client = YandexTravel(token="test-token", base="https://api.test", opener=self.http, sleep=lambda s: None)
        self.reg["yandex"] = YandexTravelConnector(self.bot.notify_admins, self.store, client)

    def book(self, paid):
        self.msg(100, YANDEX.replace("18 900", f"{paid:,}".replace(",", " ")) +
                 "\nhttps://travel.yandex.ru/hotels/kazan/azimut/\nНомер: Стандарт\nпитание завтрак\n")
        self.cb(100, "confirm")
        return self.store.booking(1)

    def test_yandex_booking_checked_by_api(self):
        b = self.book(18000)          # 17 900 — дешевле на 100 ₽, ниже порога: просто записываем
        self.assertEqual(b["connector"], "yandex")
        row = self.store._q("SELECT price, source FROM checks", one=True)
        self.assertEqual((row["price"], row["source"]), (17900, "yandex"))
        self.assertEqual(self.store.kv_get("yandex_hotel:1"), "222")            # отель запомнен
        self.assertEqual(sum("/offers/" in c for c in self.http.calls), 2)    # дождались complete

    def test_big_drop_goes_to_admin_then_client(self):
        self.book(21900)
        self.assertIn("/price 1 17900", self.tg.last(1))
        self.msg(1, "/price 1 17900")
        self.assertIn("подешевел на 4 000 ₽", self.tg.last(100))

    def test_manual_yandex_booking_switches_to_api(self):
        self.reg.pop("yandex")
        b = self.book(18900)
        self.assertEqual(b["connector"], "manual")
        self.reg["yandex"] = YandexTravelConnector(self.bot.notify_admins, self.store,
                                                   YandexTravel(token="test-token", base="https://api.test", opener=FakeHTTP(), sleep=lambda s: None))
        self.bot.tracker.check_one(self.store.booking(1))
        self.assertEqual(self.store.booking(1)["connector"], "yandex")

    def test_off_without_token(self):
        with mock.patch.object(config, "YANDEX_TRAVEL_TOKEN", ""):
            self.assertFalse(YandexTravelConnector(lambda t: None).can_handle(B))


if __name__ == "__main__":
    unittest.main()
