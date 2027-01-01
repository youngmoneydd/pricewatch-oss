"""Тексты подтверждений с разных площадок (tests/booking_samples.py) разбираются целиком."""
import os
import sys
import unittest
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.parser import missing, parse_booking  # noqa: E402
from booking_samples import S  # noqa: E402

TODAY = date(2026, 11, 4)

EXPECTED = {
    "B1_ostrovok": dict(platform="Островок", hotel="Radisson Rosa Khutor", city="Сочи", room="Стандарт с видом на горы",
                        meal="breakfast", guests=2, checkin="2026-12-30", checkout="2027-01-03", price=84600,
                        cancel_until="2026-12-25"),
    "B2_yandex": dict(platform="Яндекс Путешествия", hotel="Гостиница «Азимут Отель Казань»", city="Казань",
                      meal="nomeal", guests=2, checkin="2026-12-31", checkout="2027-01-02", price=18900,
                      cancel_until="2026-12-28"),
    "B3_otello": dict(platform="Отелло", hotel="Отель Чеботарёвъ", city="Сочи", meal="breakfast", guests=2,
                      checkin="2027-01-12", checkout="2027-01-15", price=21450, cancel_until="2027-01-10"),
    "B4_sutochno": dict(platform="Суточно", hotel="2-комнатная квартира", address="Сочи, Депутатская улица, 9",
                        guests=4, checkin="2027-02-05", checkout="2027-02-09", price=32000, cancel_until="2027-02-01"),
    "B5_booking": dict(platform="Booking", hotel="Jumeirah Beach Hotel Dubai", city="Дубай", guests=2,
                       checkin="2026-12-10", checkout="2026-12-13", price=248300, cancel_until="2026-12-07"),
    "B6_ostrovok_business": dict(platform="Островок Командировки", hotel="Cosmos Moscow Paveletskaya", city="Москва",
                                 guests=1, checkin="2026-11-17", checkout="2026-11-20", price=27300,
                                 cancel_until="2026-11-16"),
    "B7_airbnb": dict(platform="Airbnb", hotel="Апартаменты с видом на море", city="Сочи", guests=2,
                      checkin="2027-02-20", checkout="2027-02-23", price=27840, cancel_until="2027-02-13"),
}


class SamplesTest(unittest.TestCase):
    def test_platform_samples(self):
        for name, want in EXPECTED.items():
            d = parse_booking(S[name], TODAY)
            for k, v in want.items():
                self.assertEqual(d.get(k), v, f"{name}: {k}")
            self.assertEqual(missing(d), [], name)
        self.assertNotIn("room", parse_booking(S["B7_airbnb"], TODAY))   # «Бронирование подтверждено: …» — не номер




    def test_english_formats(self):
        from app.parser import find_dates, parse_money
        self.assertEqual(parse_money("Price RUB 23,783.00"), 23783)
        self.assertEqual(parse_money("Стоимость 23 783,00 ₽"), 23783)
        self.assertEqual([d.isoformat() for _, d in find_dates("Sep 2, 2026 · Wed  September 3, 2026", TODAY)],
                         ["2026-09-02", "2026-09-03"])

    def test_incomplete_sample(self):
        d = parse_booking(S["B8_incomplete"], TODAY)
        self.assertEqual((d["hotel"], d["price"]), ("Отель Морская звезда", 15000))
        self.assertEqual(missing(d), ["checkin", "checkout", "cancel_until", "address"])


if __name__ == "__main__":
    unittest.main()


class BookingPdfTest(unittest.TestCase):
    """PDF Booking.com «Подтверждение» (обезличен): колонки ЗАЕЗД/ОТЪЕЗД, «ĸ» вместо «к», «круглосуточно»."""


    def test_suspicious(self):
        from datetime import date
        from app.parser import suspicious
        d = {"hotel": "6724.943.986", "checkin": "2026-10-25", "checkout": "2027-10-02", "cancel_until": "2026-10-25"}
        self.assertEqual(suspicious(d, date(2026, 10, 25)), {"hotel", "checkin", "checkout"})


class DirectHotelSiteTest(unittest.TestCase):
    """Бронь на сайте самого отеля (скриншот письма «Курорт Заокские Поля», обезличен)."""

