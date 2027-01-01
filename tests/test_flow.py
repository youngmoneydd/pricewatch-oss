"""Сквозной тест без сети: python -m unittest discover tests"""
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["ADMIN_IDS"] = "1"

from app import config  # noqa: E402
config.ADMIN_IDS = {1}
config.DEFAULT_CONNECTOR = "manual"  # браузерные тесты — отдельно, с поддельной страницей
from app.bot import Bot  # noqa: E402
from app.connectors import PriceConnector, PriceResult, build_registry  # noqa: E402
from app.parser import missing, parse_booking  # noqa: E402
from app.storage import Storage  # noqa: E402
from app.tracker import Tracker  # noqa: E402

TODAY = date(2026, 10, 31)

OSTROVOK = """Островок: бронирование подтверждено
Номер заказа 123456789
Отель: Radisson Rosa Khutor
Номер: Стандарт с видом на горы
Заезд: 30 декабря 2026, после 15:00
Выезд: 3 января 2027, до 12:00
2 взрослых
Бесплатная отмена до 25 декабря 2026 23:59 (МСК)
Итого: 84 600 ₽
https://ostrovok.ru/hotel/russia/sochi/mid123/radisson_rosa_khutor/
"""

YANDEX = """Яндекс Путешествия
Гостиница «Азимут Отель Казань»
Казань, ул. Габдуллы Тукая, 72
31.12.2026 — 02.01.2027
Стоимость 18 900 руб.
Отмена без штрафа до 28.12.2026
"""


FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
HAS_OCR = all(shutil.which(t) for t in ("tesseract", "pdftotext", "pdftoppm"))

# Формат из приложения: подпись и дата на разных строках, месяц сокращён
SPLIT_LINES = """Отель Мрия
Заезд с 16:00
28 дек 2026
Выезд до 14:00
3 янв 2027
Бесплатная отмена до
20 дек. 2026 г.
Итого 120 500 ₽
"""


class FakeTG:
    def __init__(self):
        self.sent = []
        self.files = {}

    def download(self, file_id):
        return self.files[file_id]

    def typing(self, chat):
        pass

    def send_document(self, chat, name, data, caption=None):
        self.sent.append((chat, f"[файл {name}] {caption or ''}", None))

    def send(self, chat, text, reply_markup=None):
        self.sent.append((chat, text, reply_markup))

    def answer_cb(self, *a, **k):
        self.sent.append(("cb", a, k))

    def edit_markup(self, *a):
        pass

    def call(self, method, **params):
        self.sent.append(("api", method, params))
        return True

    def edit_text(self, chat, mid, text, reply_markup=None):
        self.sent.append((chat, text, reply_markup))

    def buttons(self, chat):
        kb = next(k for c, t, k in reversed(self.sent) if c == chat and isinstance(t, str))
        return {b["text"]: b["callback_data"] for row in (kb or {}).get("inline_keyboard", []) for b in row}

    def last(self, chat):
        return next(t for c, t, _ in reversed(self.sent) if c == chat and isinstance(t, str))


class ParserTest(unittest.TestCase):
    def test_ostrovok(self):
        d = parse_booking(OSTROVOK, TODAY)
        self.assertEqual(d["platform"], "Островок")
        self.assertEqual(d["hotel"], "Radisson Rosa Khutor")
        self.assertEqual(d["room"], "Стандарт с видом на горы")
        self.assertEqual(d["checkin"], "2026-12-30")
        self.assertEqual(d["checkout"], "2027-01-03")
        self.assertEqual(d["cancel_until"], "2026-12-25")
        self.assertEqual(d["price"], 84600)
        self.assertEqual(d["guests"], 2)
        self.assertIn("ostrovok.ru/hotel", d["url"])

    def test_yandex(self):
        d = parse_booking(YANDEX, TODAY)
        self.assertEqual(d["platform"], "Яндекс Путешествия")
        self.assertIn("Азимут", d["hotel"])
        self.assertEqual((d["checkin"], d["checkout"]), ("2026-12-31", "2027-01-02"))
        self.assertEqual(d["price"], 18900)
        self.assertEqual(d["cancel_until"], "2026-12-28")


    def test_split_lines_and_short_months(self):
        d = parse_booking(SPLIT_LINES, TODAY)
        self.assertEqual((d["checkin"], d["checkout"]), ("2026-12-28", "2027-01-03"))
        self.assertEqual(d["cancel_until"], "2026-12-20")
        self.assertEqual(d["price"], 120500)

    def test_address_and_city(self):
        d = parse_booking(YANDEX, TODAY)
        self.assertEqual((d["address"], d["city"]), ("Казань, ул. Габдуллы Тукая, 72", "Казань"))
        d = parse_booking("Отель: Звезда\nАдрес: 354392, Краснодарский край, г. Сочи, наб. Панорама, 4", TODAY)
        self.assertEqual(d["city"], "Сочи")
        d = parse_booking(OSTROVOK, TODAY)                      # адреса нет — город из ссылки
        self.assertEqual(d["city"], "Sochi")
        self.assertNotIn("address", missing(d))                # есть ссылка — отель и так однозначен


    def test_meal(self):
        from app.parser import find_meal
        cases = {"Питание: Завтрак включён": "breakfast", "Без питания": "nomeal",
                 "Завтрак не включён": "nomeal", "Тариф: завтрак и ужин": "half-board",
                 "Завтрак, обед и ужин включены": "full-board", "Всё включено": "all-inclusive",
                 "Room only": "nomeal", "Полупансион": "half-board", "Номер Делюкс": None}
        for text, want in cases.items():
            self.assertEqual(find_meal(text), want, text)
        self.assertEqual(parse_booking(OSTROVOK + "Питание: завтрак «шведский стол»\n", TODAY)["meal"], "breakfast")
        self.assertNotIn("meal", parse_booking(OSTROVOK, TODAY))

    def test_meal_edit(self):
        from app.parser import apply_edit
        for text, want in (("питание завтрак", "breakfast"), ("питание без", "nomeal"),
                           ("Питание: всё включено", "all-inclusive")):
            d = {}
            self.assertEqual(apply_edit(d, text, TODAY), (True, None))
            self.assertEqual(d["meal"], want)

    def test_month_variants(self):
        from app.parser import find_dates
        got = [d.isoformat() for _, d in find_dates(
            "5 мая; 1 мар 2027; 12 Dec 2026; 3 марта; 7 сент.; 2 нояб 2026; Зянв 2027", TODAY)]
        self.assertEqual(got, ["2027-05-05", "2027-03-01", "2026-12-12", "2027-03-03",
                               "2027-09-07", "2026-11-02", "2027-01-03"])




class FlowBase(unittest.TestCase):
    def setUp(self):
        # Fixed test clock; tests must not depend on the execution date.
        class FixedDate(date):
            @classmethod
            def today(cls):
                return TODAY
        for module in ("app.tracker.date", "app.webapp.date", "app.parser.date"):
            patch = mock.patch(module, FixedDate)
            patch.start()
            self.addCleanup(patch.stop)
        patch = mock.patch("app.bot.today", lambda: TODAY)
        patch.start()
        self.addCleanup(patch.stop)
        self.tmp = tempfile.mkdtemp()
        self.store = Storage(os.path.join(self.tmp, "t.db"))
        self.tg = FakeTG()
        holder = {}
        self.reg = build_registry(lambda t: holder["b"].notify_admins(t))
        self.tracker = Tracker(self.store, self.reg, self.tg)
        self.bot = holder["b"] = Bot(self.store, self.tg, self.tracker, self.reg)
        self.bot.spawn = lambda f, *a: f(*a)  # в тестах без фоновых потоков

    def msg(self, chat, text):
        self.bot.handle({"message": {"chat": {"id": chat}, "from": {"id": chat, "username": "u"}, "text": text}})

    def cb(self, chat, data):
        self.bot.handle({"callback_query": {"id": "x", "data": data, "from": {"id": chat},
                                            "message": {"chat": {"id": chat}, "message_id": 5}}})



class FlowTest(FlowBase):
    def test_full_cycle(self):
        user = 100
        # бронь без срока отмены → бот просит дополнить
        self.msg(user, OSTROVOK.replace("Бесплатная отмена до 25 декабря 2026 23:59 (МСК)\n", ""))
        self.assertIn("Не хватает: бесплатная отмена до", self.tg.last(user))
        self.cb(user, "confirm")  # не даст подтвердить
        self.assertIsNone(self.store.booking(1))
        self.msg(user, "отмена 25.12.2026")
        self.assertIn("25.12.2026", self.tg.last(user))
        self.cb(user, "confirm")
        b = self.store.booking(1)
        self.assertEqual(b["paid_price"], 84600)
        self.assertIn("Слежу до 25.12.2026", self.tg.last(user))
        self.assertEqual(self.store.booking(1)["status"], "active")

        # трекер → ручной коннектор шлёт задание админу
        self.tracker.run_due()
        self.assertIn("/price 1", self.tg.last(1))
        # сразу повторно не дёргает
        n = len(self.tg.sent)
        self.tracker.run_due()
        self.assertEqual(n, len(self.tg.sent))

        # незначительное снижение — молчим
        self.msg(1, "/price 1 84300")
        self.assertIn("ниже порога", self.tg.last(1))
        # заметное — пишем клиенту
        self.msg(1, "/price 1 79 900")
        self.assertIn("подешевел на 4 700 ₽", self.tg.last(user))
        self.assertIn("25.12.2026", self.tg.last(user))
        # та же цена повторно — не спамим
        self.msg(1, "/price 1 79900")
        self.assertIn("уже сообщал", self.tg.last(1))

        # клиент перебронировал
        self.cb(user, "rebooked:1:79900")
        self.assertEqual(self.store.booking(1)["paid_price"], 79900)
        s = self.store.stats()
        self.assertEqual((s["rebooked"], s["saved_rub"], s["with_drop"]), (1, 4700, 1))

        # /list и /stats работают
        self.msg(user, "/list")
        self.assertIn("b:1", self.tg.buttons(user).values())
        self.msg(1, "/stats")
        self.assertIn("сэкономили всего 4 700 ₽", self.tg.last(1))

        # чужую бронь остановить нельзя
        self.msg(200, "/stop 1")
        self.assertIn("Не нашёл", self.tg.last(200))

        # после срока отмены — завершаем
        self.assertTrue(self.tracker.expire_if_needed(self.store.booking(1), date(2026, 12, 26)))
        self.assertEqual(self.store.booking(1)["status"], "expired")

    def test_auto_connector_and_fallback(self):
        class Fake(PriceConnector):
            name, title = "fake", "Тестовый"
            calls = 0

            def check(self, b):
                Fake.calls += 1
                if Fake.calls == 1:
                    raise RuntimeError("сайт не ответил")
                return PriceResult(price=15000, url="https://example/new")

        self.reg["fake"] = Fake()
        self.msg(100, YANDEX)
        self.cb(100, "confirm")
        self.msg(1, "/connector 1 fake")
        n = len(self.tg.sent)
        self.msg(1, "/check 1")                      # упал → ручная проверка админу
        self.assertTrue(any("/price 1" in t for c, t, _ in self.tg.sent[n:] if c == 1))
        self.msg(1, "/check 1")                      # второй раз сработал
        self.assertIn("подешевел на 3 900 ₽", self.tg.last(100))
        self.assertIn("https://example/new", self.tg.last(100))





    def test_unsupported_document(self):
        self.bot.handle({"message": {"chat": {"id": 100}, "from": {"id": 100},
                                     "document": {"file_id": "D", "file_name": "a.docx"}}})
        self.assertIn("формат я не читаю", self.tg.last(100))

    def test_meal_shown_and_saved(self):
        self.msg(100, OSTROVOK)
        self.assertIn("питание: ❓ не указано", self.tg.last(100))
        self.msg(100, "питание завтрак")
        self.assertIn("питание: завтрак", self.tg.last(100))
        self.cb(100, "confirm")
        self.assertEqual(self.store.booking(1)["meal"], "breakfast")
        self.msg(100, "/edit 1")
        self.msg(100, "питание без питания")
        self.assertEqual(self.store.booking(1)["meal"], "nomeal")

    def test_old_db_gets_meal_column(self):
        import sqlite3
        path = os.path.join(self.tmp, "old.db")
        db = sqlite3.connect(path)
        db.execute("CREATE TABLE bookings (id INTEGER PRIMARY KEY, chat_id INTEGER, paid_price INTEGER)")
        db.execute("INSERT INTO bookings VALUES (1, 5, 100)")
        db.commit()
        db.close()
        self.assertIsNone(Storage(path).booking(1)["meal"])

    def test_dates_in_links_and_closed_sites(self):
        from app.browser import with_dates
        from app.connectors.browser import BrowserConnector
        self.assertTrue(with_dates("https://otello.ru/hotel/42", "Отелло", "2026-12-10", "2026-12-13", 2)
                        .endswith("?checkin=2026-12-10&checkout=2026-12-13&adults=2"))
        self.assertIn("in=10.12.2026&out=13.12.2026",
                      with_dates("https://101hotels.com/main/cities/sochi/x.html", "101Hotels", "2026-12-10", "2026-12-13", 2))
        bc = BrowserConnector(lambda t: None)
        for url, platform in (("https://www.avito.ru/sochi/kvartiry/x_123456789", "Авито"),
                              ("https://www.airbnb.ru/rooms/19201836", "Airbnb"),
                              ("https://travel.yandex.ru/hotels/sochi/x/", "Яндекс Путешествия")):
            self.assertFalse(bc.can_handle({"url": url, "platform": platform}), url)
        self.assertTrue(bc.can_handle({"url": "https://otello.ru/hotel/42", "platform": "Отелло"}))

    def test_yandex_goes_to_manual_check(self):
        from app.connectors.browser import BrowserConnector
        self.reg["browser"] = BrowserConnector(self.bot.notify_admins, fetcher=lambda *a, **k: 1 / 0)
        self.msg(100, YANDEX + "\nhttps://travel.yandex.ru/hotels/kazan/azimut/\n")
        self.msg(100, "питание завтрак")
        with mock.patch.object(config, "DEFAULT_CONNECTOR", "browser"):
            self.cb(100, "confirm")
        self.assertEqual(self.store.booking(1)["connector"], "manual")
        task = self.tg.last(1)
        self.assertIn("/price 1", task)
        self.assertIn("checkinDate=2026-12-31", task)       # ссылка сразу на даты брони

        # старая бронь, заведённая на автопроверку, переводится на ручную без предупреждений
        self.store.update(1, connector="browser")
        n = len(self.tg.sent)
        self.tracker.check_one(self.store.booking(1))
        new = [t for c, t, _ in self.tg.sent[n:] if c == 1]
        self.assertEqual(len(new), 1)
        self.assertNotIn("не сработала", new[0])
        self.assertEqual(self.store.booking(1)["connector"], "manual")

    def test_owner_manages_admins(self):
        self.msg(7, "/addadmin 8")                          # посторонний: команда для него не существует
        self.assertIn("Не знаю такой команды", self.tg.last(7))

        self.msg(1, "/addadmin 7")                          # 1 — главный (ADMIN_IDS)
        self.assertIn("Добавил админа 7", self.tg.last(1))
        self.assertIn("Вас сделали админом", self.tg.last(7))
        self.assertTrue(any(c == "api" and t == "setMyCommands" and k["scope"]["chat_id"] == 7
                            for c, t, k in self.tg.sent))

        # добавленный админ получает задания и пользуется админскими командами
        self.msg(100, YANDEX)
        self.cb(100, "confirm")
        to7 = [t for c, t, _ in self.tg.sent if c == 7 and isinstance(t, str)]
        self.assertTrue(any("Новая бронь #1" in t for t in to7))
        self.assertIn("Адрес: Казань, ул. Габдуллы Тукая, 72", to7[-1])   # задание на проверку
        self.assertIn("Оплачено: 18 900 ₽", to7[-1])
        self.msg(7, "/price 1 18000")
        self.assertIn("подешевел", self.tg.last(100))
        self.msg(7, "/addadmin 8")                          # но управлять админами не может
        self.assertIn("только главный", self.tg.last(7))
        self.msg(7, "/deladmin 1")
        self.assertIn("только главный", self.tg.last(7))

        self.msg(1, "/deladmin 1")
        self.assertIn("Главного админа", self.tg.last(1))
        self.msg(1, "/admins")
        self.assertIn("Убрать 7", self.tg.buttons(1))
        self.cb(1, self.tg.buttons(1)["Убрать 7"])
        self.assertNotIn(7, self.store.extra_admins())
        self.msg(7, "/stats")
        self.assertIn("Не знаю такой команды", self.tg.last(7))

        self.msg(1, "/addadmin @u")                         # по username того, кто присылал брони
        self.assertIn("Добавил админа 100", self.tg.last(1))

    def test_bookings_screen_buttons(self):
        self.msg(100, YANDEX)
        self.cb(100, "confirm")
        self.msg(100, "/list")
        (label, data), = self.tg.buttons(100).items()
        self.assertIn("Азимут", label)
        self.assertIn("31.12–02.01", label)

        self.cb(100, data)                                  # открыть бронь
        self.assertIn("Статус: слежу", self.tg.last(100))
        btn = self.tg.buttons(100)
        self.assertEqual(set(btn), {"Изменить", "Не следить", "Удалить", "Все брони"})

        self.cb(100, btn["Изменить"])                       # правка кнопками, без /edit и /done
        self.msg(100, "цена 20 000")
        self.assertIn("Сохранил", self.tg.last(100))
        self.cb(100, self.tg.buttons(100)["Готово"])
        self.assertEqual(self.store.booking(1)["paid_price"], 20000)
        self.msg(100, "Привет")                             # после «Готово» — уже не правка
        self.assertIn("не похоже на подтверждение брони", self.tg.last(100))
        self.assertEqual(self.store.booking(1)["paid_price"], 20000)

        self.cb(100, btn["Не следить"])
        self.assertEqual(self.store.booking(1)["status"], "stopped")
        self.assertIn("Следить снова", self.tg.buttons(100))
        self.cb(100, self.tg.buttons(100)["Следить снова"])
        self.assertEqual(self.store.booking(1)["status"], "active")

        self.cb(200, "stop:1")                              # чужую бронь кнопкой не остановить
        self.assertEqual(self.store.booking(1)["status"], "active")

        self.cb(100, "list")
        self.assertIn("Ваши брони", self.tg.last(100))

    def test_edit_saved_booking(self):
        self.msg(100, YANDEX)
        self.cb(100, "confirm")
        self.msg(100, "/edit 1")
        self.msg(100, "цена 20 000")
        self.msg(100, "/done")
        self.assertEqual(self.store.booking(1)["paid_price"], 20000)
        self.msg(100, "Привет")  # после /done это уже не правка
        self.assertIn("не похоже на подтверждение брони", self.tg.last(100))
        self.assertEqual(self.store.booking(1)["paid_price"], 20000)
        self.assertIsNone(self.store.get_draft(100))

    @mock.patch('app.bot.today', lambda: date(2026, 7, 1))
    def test_non_refundable_is_not_tracked(self):
        self.msg(100, open(os.path.join(FIXTURES, "emails", "booking_en_alaqah.txt")).read())
        text = self.tg.last(100)
        self.assertIn("бесплатная отмена: нет, невозвратный тариф", text)
        self.assertIn("2 324 AED", text)
        self.assertIn("следить за ценой нет смысла", text)
        self.assertEqual(set(self.tg.buttons(100)), {"Понятно"})
        self.cb(100, "confirm")                                  # старая кнопка из истории чата
        self.assertIsNone(self.store.booking(1))
        self.msg(100, "отмена 05.08.2026")                       # а если отмена всё-таки есть
        self.assertIn("Следить за ценой", self.tg.buttons(100))

    @mock.patch('app.bot.today', lambda: date(2026, 7, 1))
    def test_foreign_currency_booking(self):
        from app.browser import with_dates
        from app.money import significant
        self.msg(100, open(os.path.join(FIXTURES, "emails", "booking_en_alaqah.txt")).read())
        self.msg(100, "отмена 05.08.2026")
        self.cb(100, "confirm")
        b = self.store.booking(1)
        self.assertEqual((b["paid_price"], b["currency"]), (2324, "AED"))
        self.assertIn("подешевеет хотя бы на 3 %", self.tg.last(100))
        self.assertIn("selected_currency=AED", with_dates(b["url"], b["platform"], b["checkin"], b["checkout"], 2, "AED"))
        self.assertTrue(significant(2324, 2200, "AED"))          # −5 %: для дирхамов рублёвый порог не нужен
        self.assertFalse(significant(2324, 2300, "AED"))         # −1 %
        self.assertFalse(significant(84600, 84300, "RUB"))       # рубли: −300 ₽ меньше порога
        self.msg(1, "/price 1 2100")
        self.assertIn("Было: 2 324 AED", self.tg.last(100))
        self.assertIn("Сейчас: 2 100 AED", self.tg.last(100))

    def test_reversed_dates_are_reported(self):
        self.msg(100, YANDEX.replace("31.12.2026 — 02.01.2027", "Заезд 02.01.2027\nВыезд 31.12.2026"))
        self.assertIn("Выезд (31.12.2026) раньше заезда (02.01.2027)", self.tg.last(100))
        self.msg(100, "даты 31.12.2026 - 02.01.2027")
        self.assertIn("Всё верно?", self.tg.last(100))
        self.assertNotIn("раньше заезда", self.tg.last(100))



# Видимый текст страницы отеля, как его отдаёт браузер (inner_text)
HOTEL_TEXT = """Гранд Отель Поляна
Номера
Стандарт с видом на горы
Завтрак включён Бесплатная отмена до 20 декабря 98 500 ₽
Делюкс с балконом
Без питания Невозвратный тариф 129 900 ₽
Без питания Бесплатная отмена до 20 декабря 139 900 ₽
Завтрак включён Бесплатная отмена до 20 декабря 151 000 ₽
Люкс
Завтрак включён Бесплатная отмена до 20 декабря 240 000 ₽
"""
BOOKING = {"id": 1, "paid_price": 148300, "room": "Делюкс с балконом", "checkin": "2026-12-28",
           "checkout": "2027-01-03", "url": "https://ostrovok.ru/hotel/russia/sochi/mid1/grand/",
           "platform": "Островок", "guests": 2, "notified_price": None, "hotel": "Гранд Отель Поляна",
           "meal": "nomeal"}


class PriceFindTest(unittest.TestCase):
    def test_same_room_free_cancel(self):
        from app.pricefind import find_price
        f = find_price(HOTEL_TEXT, BOOKING)
        # не невозвратный 129 900 и не «Стандарт» 98 500, а тот же номер с бесплатной отменой
        self.assertEqual((f.price, f.confidence), (139900, "high"))

    def test_meal_must_match(self):
        from app.pricefind import find_price
        # с завтраком тот же номер стоит 151 000, а не 139 900 без питания
        f = find_price(HOTEL_TEXT, {**BOOKING, "meal": "breakfast"})
        self.assertEqual((f.price, f.confidence), (151000, "high"))
        f = find_price(HOTEL_TEXT, {**BOOKING, "meal": "all-inclusive"})
        self.assertIsNone(f.price)
        self.assertIn("всё включено", f.note)

    def test_meal_unknown_needs_admin(self):
        from app.pricefind import find_price
        f = find_price(HOTEL_TEXT, {**BOOKING, "meal": None})
        self.assertEqual((f.price, f.confidence), (139900, "medium"))

    def test_nightly_price(self):
        from app.pricefind import find_price
        f = find_price("Делюкс с балконом\nБесплатная отмена\n23 300 ₽ за ночь", BOOKING)
        self.assertEqual(f.price, 23300 * 6)

    def test_sold_out(self):
        from app.pricefind import find_price
        f = find_price("Делюкс с балконом\nНет свободных номеров на эти даты\nЛюкс\n240 000 ₽", BOOKING)
        self.assertTrue(f.sold_out)

    def test_with_dates(self):
        from app.browser import with_dates
        u = with_dates(BOOKING["url"], "Островок", "2026-12-28", "2027-01-03", 2)
        self.assertIn("dates=28.12.2026-03.01.2027", u)
        self.assertIn("guests=2", u)
        u = with_dates("https://travel.yandex.ru/hotels/sochi/grand/?x=1", None, "2026-12-28", "2027-01-03", None)
        self.assertIn("checkinDate=2026-12-28", u)
        self.assertIn("checkoutDate=2027-01-03", u)


class BrowserConnectorTest(FlowBase):
    """Автопроверка с поддельным браузером: что получает клиент и админ."""

    def setUp(self):
        super().setUp()
        from app.browser import Page
        from app.connectors.browser import BrowserConnector
        self.page_text = HOTEL_TEXT
        self.page_json = []
        self.files = []

        def fake_fetch(url, capture_json=False):
            if self.page_text is None:
                from app.browser import BrowserError
                raise BrowserError("сайт не пустил браузер (капча)")
            return Page(url=url, text=self.page_text, screenshot=b"jpg", json=self.page_json)
        self.reg["browser"] = BrowserConnector(self.bot.notify_admins,
                                               lambda n, d, c=None: self.files.append(n), fake_fetch)
        config.DEFAULT_CONNECTOR = "browser"
        self.addCleanup(setattr, config, "DEFAULT_CONNECTOR", "manual")
        self.addCleanup(setattr, config, "BROWSER_TRUST", 0)

    def book(self, paid):
        self.msg(100, OSTROVOK.replace("84 600", f"{paid:,}".replace(",", " "))
                 .replace("Стандарт с видом на горы", "Делюкс с балконом") + "Питание: без питания\n")
        self.cb(100, "confirm")
        return self.store.booking(1)

    def test_no_drop_recorded_silently(self):
        b = self.book(139900)
        self.assertEqual(b["connector"], "browser")
        checks = self.store._q("SELECT price, source FROM checks")
        self.assertEqual([tuple(r) for r in checks], [(139900, "browser")])
        self.assertFalse(any("Проверь цену" in t or "подешевел" in t for c, t, _ in self.tg.sent))

    def test_drop_needs_admin_confirmation(self):
        self.book(148300)
        self.assertIn("похоже, подешевело", self.tg.last(1))
        self.assertIn("/price 1 139900", self.tg.last(1))
        self.assertEqual(self.files, ["booking1.jpg"])
        self.assertFalse(any("подешевел на" in t for c, t, _ in self.tg.sent if c == 100))
        self.msg(1, "/price 1 139900")
        self.assertIn("подешевел на 8 400 ₽", self.tg.last(100))

    def test_trust_mode_notifies_client(self):
        config.BROWSER_TRUST = 1
        self.book(148300)
        self.assertIn("подешевел на 8 400 ₽", self.tg.last(100))
        self.assertIn("dates=30.12.2026-03.01.2027", self.tg.last(100))

    def test_captcha_falls_back_to_manual(self):
        self.page_text = None
        self.book(148300)
        admin = [t for c, t, _ in self.tg.sent if c == 1]
        self.assertTrue(any("Автопроверка брони #1 не сработала" in t and "капча" in t for t in admin))
        self.assertIn("/price 1", self.tg.last(1))

    def test_no_url_uses_manual(self):
        self.msg(100, YANDEX)
        self.cb(100, "confirm")
        self.assertEqual(self.store.booking(1)["connector"], "manual")

    def test_room_not_found_goes_manual_not_alert(self):
        # на странице только «похожие отели» — их цены не должны стать «подешевело»
        self.page_text = "Похожие отели\nHoliday Inn Express\n89 695 ₽\nibis One Central\n103 435 ₽\n"
        self.book(148300)
        admin = [t for c, t, _ in self.tg.sent if c == 1]
        self.assertTrue(any("номер из брони на странице не нашёл" in t for t in admin))
        self.assertFalse(any("похоже, подешевело" in t for t in admin))
        self.assertEqual([tuple(r) for r in self.store._q("SELECT price FROM checks")], [(None,)])



def _ost_rate(room, price, free_until=None, meal="nomeal"):
    return {"cancellation_info": {"free_cancellation_before": free_until and f"{free_until}T00:00:00Z"},
            "meal_data": {"meals": [{"value": meal}]},
            "payment_options": {"payment_types": [{"show_amount": f"{price}.00", "show_currency_code": "RUB"}]},
            "rooms": [{"room_name": room, "room_data_trans": {"ru": {"main_name": room}}}]}


class OstrovokJsonTest(unittest.TestCase):
    """Синтетические тарифы для проверки структуры ответа hp/search."""

    def setUp(self):
        # Synthetic rates, intentionally containing more expensive and non-refundable alternatives.
        room = "Двухместный номер с диваном Rover"
        self.resp = [("https://ostrovok.ru/hotel/search/v1/site/hp/search?body=x", {"rates": [
            _ost_rate(room, 177196, "2026-12-24"),
            _ost_rate(room, 184710),
            _ost_rate(room, 411072, "2026-12-24", "full-board"),
            _ost_rate(room + " с видом на море", 192272, "2026-12-24"),
        ]})]
        self.b = {"paid_price": 170000, "room": "Двухместный номер с диваном Rover "
                                                "(тип кровати может измениться) для 2 гостей", "meal": "nomeal"}

    def find(self, **kw):
        from app.pricefind import find_price_ostrovok
        return find_price_ostrovok(self.resp, {**self.b, **kw})

    def test_same_room_cheapest_free_cancel(self):
        f = self.find()
        # не 184 710 (невозвратный), не номер с видом на море, а тот же номер с бесплатной отменой
        self.assertEqual((f.price, f.confidence), (177196, "high"))
        self.assertIn("2026-12-24", f.note)

    def test_address_and_city(self):
        d = parse_booking(YANDEX, TODAY)
        self.assertEqual((d["address"], d["city"]), ("Казань, ул. Габдуллы Тукая, 72", "Казань"))
        d = parse_booking("Отель: Звезда\nАдрес: 354392, Краснодарский край, г. Сочи, наб. Панорама, 4", TODAY)
        self.assertEqual(d["city"], "Сочи")
        d = parse_booking(OSTROVOK, TODAY)                      # адреса нет — город из ссылки
        self.assertEqual(d["city"], "Sochi")
        self.assertNotIn("address", missing(d))                # есть ссылка — отель и так однозначен

    def test_meal(self):
        # полный пансион того же номера — 411 072, а без питания 177 196
        f = self.find(meal="full-board", paid_price=420000)
        self.assertEqual((f.price, f.confidence), (411072, "high"))
        f = self.find(meal="breakfast")
        self.assertIsNone(f.price)
        self.assertIn("нет тарифов «завтрак»", f.note)
        f = self.find(meal=None)
        self.assertEqual((f.price, f.confidence), (177196, "medium"))
        self.assertIn("питание в брони не указано", f.note)

    def test_sea_view_is_another_room(self):
        f = self.find(room="Двухместный номер с диваном Rover с видом на море")
        self.assertEqual((f.price, f.confidence), (192272, "high"))

    def test_unknown_room(self):
        f = self.find(room="Люкс с террасой")
        self.assertIsNone(f.price)
        self.assertIn("не нашёл", f.note)

    def test_no_json_falls_back(self):
        from app.pricefind import find_price_ostrovok
        self.assertIsNone(find_price_ostrovok([("https://ostrovok.ru/api/other", {"x": 1})], self.b))

    def test_hotel_sold_out(self):
        from app.pricefind import find_price_ostrovok
        f = find_price_ostrovok([("https://ostrovok.ru/hotel/search/v1/site/hp/search", {"rates": []})], self.b)
        self.assertTrue(f.sold_out)


def _has_playwright():
    try:
        import playwright  # noqa: F401
        return True
    except ImportError:
        return False




if __name__ == "__main__":
    unittest.main()
