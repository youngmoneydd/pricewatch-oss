"""Нейросеть с поддельной моделью: без сети и без ключа. python -m unittest tests.test_llm"""
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import config, llm  # noqa: E402
from app.pricefind import find_price_llm  # noqa: E402
from tests.test_flow import FIXTURES, OSTROVOK, FlowBase  # noqa: E402


class FakeModel:
    """Подменяет HTTP-запрос к API: запоминает, что ушло, и отвечает заготовкой."""

    def __init__(self, answer):
        self.answer = answer
        self.requests = []

    def __call__(self, req, timeout=None):
        body = json.loads(req.data)
        self.requests.append(body)
        content = json.dumps(self.answer, ensure_ascii=False)
        resp = mock.MagicMock()
        resp.__enter__.return_value.read.return_value = json.dumps(
            {"choices": [{"message": {"content": content}}], "usage": {}}).encode()
        return resp

    def sent_text(self):
        c = self.requests[-1]["messages"][-1]["content"]
        return c if isinstance(c, str) else " ".join(p.get("text", "") for p in c)


class LLMBase(FlowBase):
    def model(self, answer):
        m = FakeModel(answer)
        p = mock.patch.object(llm, "_opener", return_value=m)
        p.start()
        self.addCleanup(p.stop)
        config.LLM_API_KEY = "test"
        self.addCleanup(setattr, config, "LLM_API_KEY", "")
        return m


class RedactTest(unittest.TestCase):
    def test_personal_data_removed_but_booking_kept(self):
        t = ("Здравствуйте, Иван Петров!\nНомер заказа 123456789, PIN: 4821\nГость: Ivan Petrov\n"
             "Гости: 2 взрослых\nНомер: Deluxe King\nТелефон: +7 (916) 123-45-67, 8 916 123 45 67\n"
             "ivan.p@example.invalid, карта **** 1234\nЗаезд 30.12.2026 02.01.2027, итого 84 600 ₽")
        r = llm.redact(t)
        for secret in ("Иван", "Petrov", "123456789", "4821", "916", "ivan.p", "1234"):
            self.assertNotIn(secret, r)
        for keep in ("2 взрослых", "Deluxe King", "30.12.2026 02.01.2027", "84 600 ₽"):
            self.assertIn(keep, r)


class BookingTest(LLMBase):
    def test_off_without_key(self):
        with mock.patch.object(llm, "_opener") as op:
            self.msg(100, "Отель Мрия, заезд 28.12.2026, выезд 03.01.2027, итого 120 500 ₽")
            op.assert_not_called()
        self.assertIn("Не хватает: бесплатная отмена до", self.tg.last(100))

    def test_fills_gaps_only(self):
        m = self.model({"is_booking": True, "hotel": "Чужое название", "price": 1,
                        "cancel_until": "2026-12-20", "cancel_quote": "отмена до 20.12.2026", "meal": "breakfast", "address": "Ялта, Южнобережное ш., 1"})
        self.msg(100, "Отель Мрия, заезд 28.12.2026, выезд 03.01.2027, итого 120 500 ₽\n"
                      "Гость: Иван Петров, ivan@example.invalid")
        card = self.tg.last(100)
        self.assertIn("Мрия", card)              # найденное обычным разбором не трогаем
        self.assertNotIn("Чужое", card)
        self.assertIn("120 500 ₽", card)
        self.assertIn("20.12.2026", card)         # пропуск заполнила модель
        self.assertIn("дочитала нейросеть", card)
        self.assertNotIn("Не хватает", card)
        self.assertNotIn("Иван", m.sent_text())   # персональные данные не ушли
        self.assertNotIn("ivan@", m.sent_text())

    def test_complete_text_does_not_call_model(self):
        m = self.model({})
        self.msg(100, OSTROVOK)
        self.assertEqual(m.requests, [])

    def test_model_garbage_ignored(self):
        self.model({"is_booking": True, "checkin": "вчера", "checkout": "2026-01-01", "price": "много",
                    "currency": "XYZ", "guests": 500})
        self.msg(100, "Отель Мрия, заезд 28.12.2026, выезд 03.01.2027, итого 120 500 ₽")
        self.assertIn("Не хватает: бесплатная отмена до", self.tg.last(100))

    def test_model_down_bot_still_answers(self):
        config.LLM_API_KEY = "test"
        self.addCleanup(setattr, config, "LLM_API_KEY", "")
        with mock.patch.object(llm, "_opener", return_value=mock.Mock(side_effect=OSError("timeout"))):
            self.msg(100, "Отель Мрия, заезд 28.12.2026, выезд 03.01.2027, итого 120 500 ₽")
        self.assertIn("Не хватает: бесплатная отмена до", self.tg.last(100))

    def test_screenshot_read_by_model_without_ocr(self):
        m = self.model({"is_booking": True, "hotel": "Beach Walk Hotel", "city": "Батуми", "room": "Standard Double",
                        "checkin": "2026-12-28", "checkout": "2027-01-02", "price": 640, "currency": "USD",
                        "cancel_until": "2026-12-25", "cancel_quote": "Бесплатная отмена до 25 декабря", "meal": "breakfast", "guests": 2})
        self.tg.files["F1"] = open(os.path.join(FIXTURES, "offer_two_columns.jpg"), "rb").read()
        with mock.patch("app.bot.extract_text") as ocr:
            self.bot.handle({"message": {"chat": {"id": 100}, "from": {"id": 100}, "caption": "",
                                         "photo": [{"file_id": "F1"}]}})
            ocr.assert_not_called()
        card = self.tg.last(100)
        self.assertIn("Beach Walk Hotel", card)
        self.assertIn("640 $", card)
        self.assertIn("25.12.2026", card)
        self.assertIn("Всё верно?", card)
        self.assertEqual(m.requests[-1]["messages"][-1]["content"][1]["type"], "image_url")

    def test_screenshot_falls_back_to_ocr(self):
        self.model({"is_booking": False})
        self.tg.files["F1"] = b"img"
        with mock.patch("app.bot.extract_text", return_value=OSTROVOK) as ocr:
            self.bot.handle({"message": {"chat": {"id": 100}, "from": {"id": 100},
                                         "photo": [{"file_id": "F1"}]}})
            ocr.assert_called_once()
        self.assertIn("Radisson Rosa Khutor", self.tg.last(100))


PAGE = """Radisson Rosa Khutor
Делюкс с балконом
Без питания · Бесплатная отмена
Итого за 4 ночи
139 900 ₽
Стандарт
98 000 ₽
"""


class PriceTest(LLMBase):
    B = {"hotel": "Radisson Rosa Khutor", "room": "Номер повышенной комфортности", "checkin": "2026-12-30",
         "checkout": "2027-01-03", "paid_price": 148300, "cancel_until": "2026-12-25", "meal": "nomeal"}

    def test_price_must_be_on_page(self):
        self.model({"price": 135000, "room_found": True, "quote": "135 000 ₽"})
        self.assertIsNone(find_price_llm(PAGE, self.B))

    def test_price_from_page_needs_admin(self):
        self.model({"price": 139900, "room_found": True, "quote": "139 900 ₽"})
        f = find_price_llm(PAGE, self.B)
        self.assertEqual((f.price, f.confidence), (139900, "medium"))

    def test_per_night_multiplied(self):
        self.model({"price": 35000, "per_night": True, "room_found": True, "quote": "35 000 ₽"})
        f = find_price_llm(PAGE + "35 000 ₽ за ночь\n", self.B)
        self.assertEqual(f.price, 140000)

    def test_off_without_key(self):
        self.assertIsNone(find_price_llm(PAGE, self.B))


if __name__ == "__main__":
    unittest.main()


# ---------- нейросеть в автопроверке: поиск отеля, даты, скриншот, сверка условий

from app.browser import Page  # noqa: E402
from app.connectors.browser import BrowserConnector  # noqa: E402
from tests.test_flow import BOOKING, HOTEL_TEXT  # noqa: E402

NO_PRICES = "Гранд Отель Поляна\nСочи, Эстосадок, ул. Олимпийская, 35\nВыберите даты, чтобы увидеть цены\n"


class ConditionsTest(LLMBase):
    """4. Нейросеть сверяет условия: другой отель, тариф без отмены, другое питание — цену не берём."""

    def answer(self, **kw):
        p = mock.patch.object(llm, "check_page", return_value=kw)
        p.start()
        self.addCleanup(p.stop)
        config.LLM_API_KEY = "test"
        self.addCleanup(setattr, config, "LLM_API_KEY", "")

    def test_other_hotel(self):
        self.answer(hotel_matches=False, price=139900)
        self.assertIs(find_price_llm(HOTEL_TEXT, BOOKING).hotel_ok, False)

    def test_no_free_cancel_is_other_variant(self):
        self.answer(hotel_matches=True, price=129900, room_found=True, free_cancel=False, meal="nomeal")
        f = find_price_llm(HOTEL_TEXT, {**BOOKING, "cancel_until": "2026-12-20"})
        self.assertIsNone(f.price)
        self.assertIn("нет бесплатной отмены", f.note)

    def test_other_meal_is_other_variant(self):
        self.answer(hotel_matches=True, price=151000, room_found=True, free_cancel=True, meal="breakfast")
        f = find_price_llm(HOTEL_TEXT, {**BOOKING, "cancel_until": "2026-12-20"})
        self.assertIsNone(f.price)

    def test_everything_checked_is_high(self):
        self.answer(hotel_matches=True, price=139900, room_found=True, free_cancel=True, meal="nomeal")
        f = find_price_llm(HOTEL_TEXT, {**BOOKING, "cancel_until": "2026-12-20"})
        self.assertEqual((f.price, f.confidence), (139900, "high"))
        self.assertIn("бесплатная отмена", f.note)

    def test_screenshot_when_price_not_in_text(self):
        """2. Цены в тексте нет (нарисована картинкой) — модель читает куски скриншота, уверенность medium."""
        calls = []

        def fake(text, b, n, meal, site="", images=None):
            calls.append(bool(images))
            if images:
                return {"hotel_matches": True, "price": 139900, "room_found": True, "free_cancel": True,
                        "meal": "nomeal"}
            return {"hotel_matches": True, "price": None}
        config.LLM_API_KEY = "test"
        self.addCleanup(setattr, config, "LLM_API_KEY", "")
        with mock.patch.object(llm, "check_page", side_effect=fake), \
                mock.patch.object(llm, "_tiles", return_value=[b"jpg"]):
            f = find_price_llm(NO_PRICES, {**BOOKING, "cancel_until": "2026-12-20"}, b"screenshot", [500])
        self.assertEqual(calls, [False, True])
        self.assertEqual((f.price, f.confidence), (139900, "medium"))
        self.assertIn("по скриншоту", f.note)

    def test_tiles_follow_prices(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("нет Pillow")
        import io
        buf = io.BytesIO()
        Image.new("RGB", (1366, 9000), "white").save(buf, "JPEG")
        tiles = llm._tiles(buf.getvalue(), [5000, 5100, 5200, 300, 8000], max_tiles=2)
        self.assertEqual(len(tiles), 2)
        sizes = [Image.open(io.BytesIO(t)).size for t in tiles]
        self.assertEqual(sizes, [(1366, 1600), (1366, 1600)])


class AutoCheckTest(LLMBase):
    """1 и 3. Поиск отеля без ссылки и выбор дат агентом — с поддельным браузером и моделью."""

    def setUp(self):
        super().setUp()
        config.LLM_API_KEY = "test"
        self.addCleanup(setattr, config, "LLM_API_KEY", "")
        self.addCleanup(setattr, config, "LLM_AGENT", config.LLM_AGENT)
        config.LLM_AGENT = 1
        config.DEFAULT_CONNECTOR = "browser"
        self.addCleanup(setattr, config, "DEFAULT_CONNECTOR", "manual")
        self.fetched, self.agent_runs = [], []
        self.pages = {}  # url без параметров → текст страницы
        self.agent_page = None

        def fetch(url, capture_json=False):
            self.fetched.append(url)
            return Page(url=url, final_url=url, text=self.pages.get(url.split("?")[0], NO_PRICES))

        def agent(start, decide, max_steps=12):
            self.agent_runs.append(start)
            if isinstance(self.agent_page, Exception):
                raise self.agent_page
            return self.agent_page

        self.reg["browser"] = BrowserConnector(self.bot.notify_admins, fetcher=fetch, agent_runner=agent,
                                               store=self.store)
        p = mock.patch.object(llm, "check_page", side_effect=self.check_page)
        p.start()
        self.addCleanup(p.stop)

    def check_page(self, text, b, n, meal, site="", images=None):
        if "Гранд Отель Поляна" not in (text or ""):
            return {"hotel_matches": False}
        if "139 900" in text:
            return {"hotel_matches": True, "price": 139900, "room_found": True, "free_cancel": True, "meal": "nomeal"}
        return {"hotel_matches": True, "price": None}

    def book(self, paid=139900, with_url=False):
        text = OSTROVOK.replace("Radisson Rosa Khutor", "Гранд Отель Поляна") \
            .replace("84 600", f"{paid:,}".replace(",", " ")).replace("Стандарт с видом на горы", "Делюкс с балконом")
        if not with_url:
            text = "\n".join(l for l in text.splitlines() if "http" not in l)
        text += "\nАдрес: Сочи, Эстосадок, ул. Олимпийская, 35\nПитание: без питания\n"
        self.msg(100, text)
        self.cb(100, "confirm")
        return self.store.booking(1)

    def test_finds_hotel_without_link(self):
        found = "https://ostrovok.ru/hotel/russia/sochi/mid77/grand_polyana/"
        self.agent_page = Page(url="https://ostrovok.ru/", final_url=found + "?q=123&dates=x", text=NO_PRICES)
        self.pages[found] = HOTEL_TEXT
        b = self.book()
        self.assertEqual(b["connector"], "browser")             # без ссылки, но нейросеть найдёт
        self.assertEqual(self.agent_runs, ["https://ostrovok.ru/"])
        self.assertEqual(self.store.kv_get("found_url:1"), found)  # запомнила без параметров поиска
        self.assertIn("нейросеть нашла отель", self.tg.last(1))
        checks = [tuple(r) for r in self.store._q("SELECT price, source FROM checks")]
        self.assertEqual(checks, [(139900, "browser")])
        # следующая проверка — сразу по найденной ссылке, без поиска
        self.bot.tracker.check_one(self.store.booking(1))
        self.assertEqual(len(self.agent_runs), 1)

    def test_search_rejects_other_hotel(self):
        self.agent_page = Page(url="https://ostrovok.ru/", final_url="https://ostrovok.ru/hotel/russia/sochi/mid9/other/",
                               text="Другой отель\n")
        self.book()
        self.assertIsNone(self.store.kv_get("found_url:1"))
        self.assertTrue(any("не нашёл «Гранд Отель Поляна»" in t for c, t, _ in self.tg.sent if c == 1))

    def test_agent_sets_dates_when_link_does_not(self):
        url = "https://ostrovok.ru/hotel/russia/sochi/mid123/radisson_rosa_khutor/"
        self.pages[url] = NO_PRICES   # даты из ссылки сайт не подхватил — цен нет
        self.agent_page = Page(url=url, final_url=url + "?dates=30.12.2026-03.01.2027", text=HOTEL_TEXT)
        self.book(with_url=True)
        self.assertEqual(len(self.agent_runs), 1)
        row = self.store._q("SELECT price, note FROM checks", one=True)
        self.assertEqual(row["price"], 139900)
        self.assertIn("даты на сайте выставила нейросеть", row["note"])

    def test_closed_site_checked_elsewhere(self):
        """Бронь с Яндекса (туда автопроверке нельзя): нейросеть ищет тот же отель на Островке."""
        from tests.test_flow import YANDEX
        found = "https://ostrovok.ru/hotel/russia/kazan/mid5/azimut/"
        self.agent_page = Page(url="https://ostrovok.ru/", final_url=found, text="Азимут Отель Казань\n")
        with mock.patch.object(llm, "check_page", return_value={"hotel_matches": True, "price": 17900,
                                                                 "room_found": True, "free_cancel": True}):
            self.pages[found] = "Азимут Отель Казань\nСтандарт\nБесплатная отмена 17 900 ₽\n"
            self.msg(100, YANDEX + "\nhttps://travel.yandex.ru/hotels/kazan/azimut/\nНомер: Стандарт\nпитание завтрак\n")
            self.cb(100, "confirm")
        b = self.store.booking(1)
        self.assertEqual(b["url"], "https://travel.yandex.ru/hotels/kazan/azimut/")  # своя ссылка брони не тронута
        self.assertEqual(self.store.kv_get("found_url:1"), found)
        task = self.tg.last(1)
        self.assertIn("подешевело", task)                     # 18 900 → 17 900, но цена с другого сайта —
        self.assertIn("цена на ostrovok.ru", task)            # решает админ
        self.assertNotIn("подешевел на", self.tg.last(100))

    def test_off_without_key_no_link_goes_manual(self):
        config.LLM_API_KEY = ""
        b = self.book()
        self.assertEqual(b["connector"], "manual")
        self.assertEqual(self.agent_runs, [])




class FilePolicyTest(LLMBase):
    def test_pdf_text_model_wins(self):
        """PDF: модель главнее правил (вёрстка путает правила)."""
        self.model({"is_booking": True, "hotel": "Crowne Plaza Shenzhen Futian", "city": "Шэньчжэнь",
                    "checkin": "2026-12-27", "checkout": "2026-12-29", "price": 328, "currency": "EUR",
                    "cancel_until": "2026-12-25"})
        with mock.patch("app.bot.extract_text", return_value="Отель: 6724.943.986\nЗаезд 25.12.2026\nВыезд 02.10.2027\nИтого € 328"):
            self.tg.files["F1"] = b"%PDF"
            self.bot.handle({"message": {"chat": {"id": 100}, "from": {"id": 100},
                                         "document": {"file_id": "F1", "file_name": "b.pdf", "mime_type": "application/pdf"}}})
        card = self.tg.last(100)
        self.assertIn("Crowne Plaza Shenzhen Futian", card)
        self.assertIn("27.12.2026", card)
        self.assertIn("29.12.2026", card)

    def test_text_suspicious_fields_rechecked(self):
        self.model({"is_booking": True, "hotel": "Гранд Отель Поляна", "price": 1})
        self.msg(100, "Отель: 6724.943.986\nЗаезд 28.12.2026, выезд 03.01.2027\nИтого 120 500 ₽\n"
                      "Бесплатная отмена до 20.12.2026\nАдрес: Сочи, ул. Ленина, 1")
        card = self.tg.last(100)
        self.assertIn("Гранд Отель Поляна", card)   # подозрительное поле заменено
        self.assertIn("120 500 ₽", card)            # нормальное — нет


class InventedCancelTest(unittest.TestCase):
    def test_cancel_date_needs_a_quote_with_a_number(self):
        raw = {"is_booking": True, "hotel": "Курорт Заокские Поля", "checkin": "2026-08-17", "checkout": "2026-08-20",
               "cancel_until": "2026-08-16", "cancel_quote": "Бесплатная отмена бронирования", "free_cancel_no_date": True}
        d = llm._clean_booking(raw)
        self.assertNotIn("cancel_until", d)
        self.assertTrue(d["free_cancel_no_date"])
        raw.update(cancel_quote="Бесплатная отмена за 3 дня до заезда", cancel_until="2026-08-14")
        self.assertEqual(llm._clean_booking(raw)["cancel_until"], "2026-08-14")


class PastBookingTest(FlowBase):
    def test_past_trip_is_not_tracked(self):
        self.msg(100, "Отель: Азимут\nАдрес: Казань, ул. Тукая, 72\nЗаезд 10.01.2026, выезд 12.01.2026\n"
                      "Итого 9 800 ₽\nБесплатная отмена до 05.01.2026")
        self.assertIn("уже прошла", self.tg.last(100))
        self.cb(100, "confirm")
        self.assertIsNone(self.store.booking(1))

    def test_no_date_hint(self):
        self.msg(100, "Отель: Азимут\nАдрес: Казань, ул. Тукая, 72\nЗаезд 10.12.2030, выезд 12.12.2030\n"
                      "Итого 9 800 ₽\nУсловия отмены: Бесплатная отмена бронирования")
        self.assertIn("не сказано, до какого числа", self.tg.last(100))
