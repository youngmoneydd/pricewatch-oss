"""Обработка сообщений и кнопок."""
import io
import json
import logging
import re
import threading
import zipfile

from . import config, llm, profile, quiet, referral
from .browser import BrowserError, fetch, with_dates
from .connectors import PriceResult, best_connector
from .pricefind import find_price, find_price_ostrovok
from .extract import ExtractError, extract_text, kind_of
from .parser import LABELS, MEALS, apply_edit, looks_like_booking, missing, parse_booking, score_text, suspicious
from .tracker import cur_of, money, rub, ru_date

log = logging.getLogger("bot")

HELP = (
    "Перешлите мне подтверждение брони отеля: письмо, PDF или скриншот.\n\n"
    "Я буду проверять цену этого номера. Если подешевеет, пришлю ссылку, "
    "пока старую бронь можно отменить бесплатно.\n\n"
    "Ваши брони: /list"
)

ADMIN_HELP = (
    "Админ:\n/price N 21500 — текущая цена брони N\n/soldout N — номера нет в продаже\n"
    "/pending — что ждёт проверки\n/all — все активные брони\n/check N — проверить бронь N сейчас\n"
    "/probe N — открыть страницу отеля брони N и прислать, что на ней видно (скриншот + архив)\n"
    "/connector N имя — сменить коннектор брони\n/connectors — список коннекторов\n/stats — метрики теста"
)


OWNER_HELP = (
    "Админы (только для главного):\n/admins — список\n/addadmin ID — добавить админа "
    "(ID человек узнаёт у @userinfobot; можно @username, если он уже писал боту)\n/deladmin ID — убрать\n"
    "/testers — тестировщики (их брони не видны админам)\n/addtester ID, /deltester ID"
)


def card(d, bid=None):
    head = f"Бронь #{bid}" if bid else "Проверьте бронь:"
    rows = [head]
    for k in ("platform", "hotel", "address", "room", "meal", "guests", "checkin", "checkout", "price", "cancel_until", "url"):
        v = d.get(k)
        if k == "address":
            v = v or d.get("city")
            if not v:
                rows.append("• адрес: ❓ не нашёл (напишите, например: адрес Дубай, Jumeirah Beach Road)")
                continue
        if k == "cancel_until" and not v and d.get("non_refundable"):
            rows.append("• бесплатная отмена: нет, невозвратный тариф")
            continue
        if v is None or v == "":
            v = "❓ не нашёл" if k in ("hotel", "checkin", "checkout", "price", "cancel_until") else "—"
            if k == "meal":
                v = "❓ не указано (напишите, например: питание завтрак)"
        elif k == "meal":
            v = MEALS.get(v, v)
        elif k == "price":
            v = money(v, d.get("currency"))
        elif k in ("checkin", "checkout", "cancel_until"):
            v = ru_date(v)
        rows.append(f"• {LABELS[k]}: {v}")
    return "\n".join(rows)


FIX_HINT = (
    "Чтобы поправить, напишите одной строкой, например:\n"
    "цена 24 500\nдаты 30.12.2026 - 03.01.2027\nотмена 25.12.2026\n"
    "питание завтрак\nномер Стандарт с видом на горы\nадрес Сочи, ул. Ленина, 1\nссылка https://..."
)

DONE_KB = {"inline_keyboard": [[{"text": "Готово", "callback_data": "done"}]]}
STATUS = {"active": "слежу", "stopped": "не слежу", "expired": "завершена"}


def today():
    """Сегодняшняя дата (отдельной функцией — чтобы тесты могли её подменить)."""
    from datetime import date
    return date.today()


def past_reason(d, day=None):
    """Бронь, за которой следить поздно: поездка прошла или бесплатная отмена закончилась."""
    today = (day or globals()["today"]()).isoformat()
    if d.get("checkout") and d["checkout"] < today:
        return "Эта поездка уже прошла"
    if d.get("checkin") and d["checkin"] <= today:
        return "Дата заезда уже наступила"
    if d.get("cancel_until") and d["cancel_until"] < today:
        return f"Бесплатная отмена закончилась {ru_date(d['cancel_until'])}"
    return None


def plural(n, one, few, many):
    m10, m100 = n % 10, n % 100
    if m10 == 1 and m100 != 11:
        return one
    return few if 2 <= m10 <= 4 and not 12 <= m100 <= 14 else many


def short_date(iso):
    return ru_date(iso)[:5] if iso else "?"


def booking_label(b):
    city = f", {b['city']}" if b["city"] else ""
    label = f"{b['hotel'] or 'Отель'}{city} · {short_date(b['checkin'])}–{short_date(b['checkout'])}"
    if b["status"] != "active":
        label += f" · {STATUS[b['status']]}"
    return label[:60]


class Bot:
    def __init__(self, store, tg, tracker, registry):
        self.store, self.tg, self.tracker, self.registry = store, tg, tracker, registry
        # проверки в браузере идут 15–40 с — запускаем их в фоне, чтобы бот не «зависал»
        self.spawn = lambda f, *a: threading.Thread(target=f, args=a, daemon=True).start()

    def is_owner(self, uid):
        """Главный админ (из ADMIN_IDS в .env): может добавлять и убирать других админов."""
        return uid in config.ADMIN_IDS

    def is_admin(self, uid):
        return uid in profile.admin_ids(self.store)

    def notify_admins(self, text):
        if quiet.active():
            log.info("тестовая бронь, админам не отправляю: %s", text[:100].replace("\n", " "))
            return
        for a in sorted(profile.admin_ids(self.store)):
            self.tg.send(a, text)

    def notify_admins_file(self, name, data, caption=None):
        if quiet.active():
            return
        for a in sorted(profile.admin_ids(self.store)):
            self.tg.send_document(a, name, data, caption)

    # ---------- entry point
    def handle(self, upd):
        try:
            if "callback_query" in upd:
                self.on_callback(upd["callback_query"])
            elif "message" in upd:
                self.on_message(upd["message"])
        except Exception:
            log.exception("update failed: %s", upd)

    # ---------- messages
    def on_message(self, m):
        chat = m["chat"]["id"]
        uid = m.get("from", {}).get("id", chat)
        username = m.get("from", {}).get("username")
        text = (m.get("text") or m.get("caption") or "").strip()
        if m.get("photo") or m.get("document"):
            # распознавание идёт до минуты — в фоне, чтобы бот тем временем отвечал остальным
            return self.spawn(self.on_file, chat, username, text, m)
        if not text:
            self.tg.send(chat, "Пришлите подтверждение брони: перешлите письмо или сообщение, "
                               "PDF-файл или скриншот.")
            return
        if text.startswith("/"):
            return self.on_command(chat, uid, text)

        # правка уже сохранённой брони (/edit N)
        edit_bid = self.store.kv_get(f"edit:{chat}")
        if edit_bid:
            b = self.store.booking(int(edit_bid))
            d = {k: b[k] for k in b.keys()}
            d["price"] = b["paid_price"]
            ok, err = apply_edit(d, text)
            if not ok:
                self.tg.send(chat, "Не понял правку.\n\n" + FIX_HINT, reply_markup=DONE_KB)
                return
            if err:
                self.tg.send(chat, err)
                return
            self.store.update(b["id"], hotel=d["hotel"], address=d.get("address"), city=d.get("city"),
                              currency=d.get("currency"),
                              room=d["room"], url=d["url"],
                              platform=d["platform"], guests=d["guests"], meal=d["meal"], checkin=d["checkin"],
                              checkout=d["checkout"], paid_price=d["price"],
                              cancel_until=d["cancel_until"], notified_price=None)
            self.tg.send(chat, card(d, b["id"]) + "\n\nСохранил. Можно поправить что-то ещё.", reply_markup=DONE_KB)
            return

        draft = self.store.get_draft(chat)
        if draft:
            ok, err = apply_edit(draft, text)
            if ok:
                if err:
                    self.tg.send(chat, err)
                    return
                self.store.save_draft(chat, draft)
                return self.show_draft(chat, draft)

        self.new_booking(chat, username, text)

    def on_file(self, chat, username, caption, m):
        try:
            file_text = self.read_attachment(chat, m)
            if isinstance(file_text, dict):  # скриншот уже прочитала нейросеть
                d = llm.merge(parse_booking(caption), file_text, prefer_ai=True)
                d["raw_text"] = (caption + "\n[скриншот прочитан нейросетью]").strip()
                return self.save_new(chat, username, d, from_file=True)
            if file_text:
                # подпись к файлу + распознанный текст; команды в подписи не ищем
                self.new_booking(chat, username, (caption + "\n" + file_text).strip(), from_file=True)
        except Exception:
            log.exception("file from %s failed", chat)
            self.tg.send(chat, "Не получилось прочитать файл. Пришлите бронь текстом или скриншотом.")

    def new_booking(self, chat, username, text, from_file=False):
        d = parse_booking(text)
        if not from_file and not looks_like_booking(d):
            self.tg.send(chat, "Это не похоже на подтверждение брони. Перешлите письмо, PDF или скриншот брони: "
                               "в нём должны быть отель, даты и цена.\n\nВаши брони: /list")
            return
        if llm.enabled() and (from_file or missing(d) or suspicious(d)):
            # PDF и распознанные картинки: вёрстка путает правила — модель главнее.
            # Письма: модель дозаполняет пропуски и перепроверяет подозрительное, остальное не трогает.
            # Ответ модели ждать до минуты: письма, присланные текстом, — в фоне, как файлы
            if not from_file:
                return self.spawn(self.ask_llm, chat, username, text, d)
            return self.ask_llm(chat, username, text, d, from_file)
        self.save_new(chat, username, d, from_file)

    def ask_llm(self, chat, username, text, d, from_file=False):
        self.tg.typing(chat)
        try:
            llm.merge(d, llm.read_booking_text(text), prefer_ai=from_file, override=suspicious(d))
        except Exception:
            log.exception("llm failed")
        self.save_new(chat, username, d, from_file)

    def save_new(self, chat, username, d, from_file=False):
        d["username"] = username
        self.store.save_draft(chat, d)
        self.show_draft(chat, d, from_file)

    def read_attachment(self, chat, m):
        """Текст из фото/PDF/картинки-документа. None — файла нет, False — не прочитали.
        Со включённой нейросетью скриншот читает она — тогда вернётся dict с полями брони."""
        if m.get("photo"):
            file_id, kind = m["photo"][-1]["file_id"], "image"  # последний — самый крупный
        elif m.get("document"):
            doc = m["document"]
            kind = kind_of(doc.get("file_name"), doc.get("mime_type"))
            if not kind:
                self.tg.send(chat, "Этот формат я не читаю. Пришлите PDF, скриншот или текст брони.")
                return False
            file_id = doc["file_id"]
        else:
            return None
        self.tg.send(chat, "Читаю файл, это займёт несколько секунд…")
        self.tg.typing(chat)
        try:
            data = self.tg.download(file_id)
            if kind == "image" and llm.enabled():
                ai = llm.read_booking_image(data, m.get("caption") or "")
                if ai.get("hotel") and (ai.get("price") or ai.get("checkin")):
                    return ai
                log.info("нейросеть не прочитала скриншот, распознаю обычным способом")
            return extract_text(data, kind, score_text)
        except ExtractError as e:
            self.tg.send(chat, f"{e} Пришлите бронь текстом или скриншот почётче.")
        except Exception:
            log.exception("download failed")
            self.tg.send(chat, "Не удалось скачать файл (Telegram отдаёт ботам файлы до 20 МБ). "
                               "Пришлите бронь текстом или скриншотом.")
        return False

    def show_draft(self, chat, d, from_file=False):
        miss = missing(d)
        text = card(d)
        if from_file:
            text += "\n\nРаспознано из файла, проверьте."
        elif d.get("ai"):
            text += "\n\nЧасть данных дочитала нейросеть, проверьте."
        if d.get("dates_reversed") and not d.get("checkin"):
            ci, co = d["dates_reversed"]
            text += (f"\n\nВыезд ({ru_date(co)}) раньше заезда ({ru_date(ci)}) — проверьте даты. "
                     f"Напишите, например: даты {ru_date(co)} - {ru_date(ci)}")
        if d.get("non_refundable") and not d.get("cancel_until"):
            text += ("\n\nЭто невозвратный тариф: бесплатно отменить бронь нельзя, поэтому перебронировать дешевле "
                     "не получится — следить за ценой нет смысла.\n\nЕсли бесплатная отмена всё-таки есть, напишите "
                     "до какого числа, например: отмена 25.12.2026")
            return self.tg.send(chat, text, reply_markup={"inline_keyboard": [[{"text": "Понятно", "callback_data": "cancel"}]]})
        if d.get("free_cancel_no_date") and not d.get("cancel_until"):
            text += ("\n\nВ брони написано, что отмена бесплатная, но не сказано, до какого числа. "
                     "Посмотрите условия тарифа на сайте и напишите, например: отмена 14.08.2026")
        past = past_reason(d)
        if past:
            text += f"\n\n{past} — следить за ценой уже нет смысла."
            return self.tg.send(chat, text, reply_markup={"inline_keyboard": [[{"text": "Понятно", "callback_data": "cancel"}]]})
        if miss:
            text += "\n\nНе хватает: " + ", ".join(LABELS[k] for k in miss) + ".\n\n" + FIX_HINT
        else:
            text += "\n\nВсё верно? " + FIX_HINT
        kb = {"inline_keyboard": [[
            {"text": "Следить за ценой", "callback_data": "confirm"},
            {"text": "Отмена", "callback_data": "cancel"},
        ]]}
        self.tg.send(chat, text, reply_markup=kb)

    # ---------- commands
    def on_command(self, chat, uid, text):
        parts = text.split()
        cmd = parts[0].split("@")[0].lower()
        args = parts[1:]
        admin = self.is_admin(uid)

        def bid_arg(i=0):
            try:
                return int(args[i].lstrip("#"))
            except (IndexError, ValueError):
                return None

        if cmd in ("/start", "/help"):
            if cmd == "/start" and args:
                referral.register(self.store, chat, args[0])   # пришёл по ссылке-приглашению
            self.store.ensure_user(chat)
            q = referral.quota(self.store, chat)
            text = HELP + ("" if q["unlimited"] else f"\n\n{referral.left_text(q)} Пригласить друга: /invite")
            text += ("\n\n" + ADMIN_HELP if admin else "") + ("\n\n" + OWNER_HELP if self.is_owner(uid) else "")
            self.tg.send(chat, text)
            if admin:
                profile.admin_menu(self.tg, chat)  # админ впервые написал боту — теперь меню можно включить
        elif cmd == "/invite":
            self.invite(chat)
        elif cmd == "/list":
            text, kb = self.list_screen(chat)
            self.tg.send(chat, text, reply_markup=kb)
        elif cmd == "/stop":
            b = self.own(chat, bid_arg(), admin)
            if b:
                self.store.set_status(b["id"], "stopped")
                self.tg.send(chat, f"Больше не слежу за бронью #{b['id']}.")
        elif cmd == "/edit":
            b = self.own(chat, bid_arg(), admin)
            if b:
                self.start_edit(chat, b)
        elif cmd == "/done":
            self.finish_edit(chat)
        elif not admin:
            self.tg.send(chat, "Не знаю такой команды. /help")

        # ----- admin
        elif cmd in ("/price", "/soldout"):
            bid = bid_arg()
            if not bid or not self.store.booking(bid):
                return self.tg.send(chat, "Формат: /price N 21500 или /soldout N")
            if cmd == "/soldout":
                res = PriceResult(price=None, available=False)
            else:
                m = re.search(r"\d[\d\s]*", " ".join(args[1:]))
                if not m:
                    return self.tg.send(chat, "Формат: /price N 21500 [ссылка] [комментарий]")
                url = next((a for a in args[1:] if a.startswith("http")), None)
                note = " ".join(a for a in args[1:] if not a.startswith("http") and not re.fullmatch(r"[\d\s₽]+", a)) or None
                res = PriceResult(price=int(re.sub(r"\D", "", m.group())), url=url, note=note)
            self.tg.send(chat, self.tracker.submit_result(bid, res, "manual"))
        elif cmd == "/check":
            b = self.store.booking(bid_arg() or 0)
            if not b:
                return self.tg.send(chat, "Формат: /check N")
            self.tg.send(chat, f"Проверяю бронь #{b['id']} ({b['connector']})…")

            def run():
                r = self.tracker.check_one(b)
                self.tg.send(chat, r or f"#{b['id']}: результат придёт отдельным сообщением.")
            self.spawn(run)
        elif cmd in ("/admins", "/addadmin", "/deladmin"):
            self.admins_command(chat, uid, cmd, args)
        elif cmd in ("/testers", "/addtester", "/deltester"):
            self.testers_command(chat, uid, cmd, args)
        elif cmd == "/probe":
            self.probe(chat, args)
        elif cmd == "/pending":
            rows = self.store._q(
                """SELECT b.*, (SELECT MAX(checked_at) FROM checks c WHERE c.booking_id=b.id) last
                   FROM bookings b WHERE status='active' AND """ + self.store._real("b.") + """
                ORDER BY last IS NOT NULL, last""")
            if not rows:
                return self.tg.send(chat, "Активных броней нет.")
            self.tg.send(chat, "\n".join(
                f"#{r['id']} {r['hotel']} · {r['connector']} · последняя проверка: {r['last'] or 'не было'}"
                for r in rows))
        elif cmd == "/all":
            rows = self.store.active_bookings()
            self.tg.send(chat, "\n\n".join(card({**dict(r), "price": r["paid_price"]}, r["id"]) + f"\n• клиент: @{r['username'] or r['chat_id']}" for r in rows) or "Пусто")
        elif cmd == "/connectors":
            self.tg.send(chat, "\n".join(f"{c.name} — {c.title}" for c in self.registry.values()))
        elif cmd == "/connector":
            bid = bid_arg()
            name = args[1] if len(args) > 1 else None
            if not bid or name not in self.registry:
                return self.tg.send(chat, "Формат: /connector N имя. Имена: " + ", ".join(self.registry))
            self.store.update(bid, connector=name)
            self.tg.send(chat, f"Бронь #{bid} теперь проверяет {name}.")
        elif cmd == "/stats":
            s = self.store.stats()
            pct = f"{100 * s['with_drop'] // s['bookings']}%" if s["bookings"] else "—"
            self.tg.send(chat,
                         f"Броней: {s['bookings']} (активных {s['active']}) от {s['users']} человек\n"
                         f"Проверок цены: {s['checks']}\n"
                         f"Цена падала хоть раз: {s['with_drop']} ({pct})\n"
                         f"Перебронировали: {s['rebooked']}, сэкономили всего {rub(s['saved_rub'])}")
        else:
            self.tg.send(chat, "Не знаю такой команды. /help")

    def probe(self, chat, args):
        """Разведка для админа: что браузер видит на странице отеля брони N (или по ссылке)."""
        b = None
        if args and args[0].lstrip("#").isdigit():
            b = self.store.booking(int(args[0].lstrip("#")))
            if not b or not b["url"]:
                return self.tg.send(chat, "У этой брони нет ссылки на отель. Добавьте: /edit N, затем ссылка https://...")
            url = with_dates(b["url"], b["platform"], b["checkin"], b["checkout"], b["guests"])
        elif args and args[0].startswith("http"):
            url = args[0]
        else:
            return self.tg.send(chat, "Формат: /probe N  или  /probe https://ссылка-на-отель")
        self.tg.send(chat, f"Открываю в браузере, это до минуты…\n{url}")

        def run():
            try:
                page = fetch(url, capture_json=True)
            except BrowserError as e:
                return self.tg.send(chat, f"Не получилось: {e}")
            except Exception as e:
                log.exception("probe failed")
                return self.tg.send(chat, f"Ошибка браузера: {e}")
            report = [f"HTTP {page.status}, {page.seconds} с, текста {len(page.text)} симв., JSON-ответов {len(page.json)}",
                      f"Итоговый адрес: {page.final_url}"]
            if b:
                f = find_price_ostrovok(page.json, b) or find_price(page.text, b)
                report.append(f"Цена для брони #{b['id']}: {f.price or '—'} (уверенность {f.confidence}: {f.note})")
                if f.snippet:
                    report.append("Откуда:\n" + f.snippet[:500])
            self.tg.send(chat, "\n".join(report))
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
                z.writestr("meta.json", json.dumps({"url": url, "final_url": page.final_url, "status": page.status,
                                                    "booking": dict(b) if b else None}, ensure_ascii=False, indent=1, default=str))
                z.writestr("page.txt", page.text)
                z.writestr("screenshot.jpg", page.screenshot)
                for i, (u, data) in enumerate(page.json[:150]):
                    z.writestr(f"json/{i:03d}.json", json.dumps({"url": u, "data": data}, ensure_ascii=False, indent=1))
            self.tg.send_document(chat, f"probe_{b['id'] if b else 'url'}.zip", buf.getvalue(),
                                  "Перешлите этот архив в чат с Claude — по нему он напишет точный парсер площадки.")
        self.spawn(run)

    def own(self, chat, bid, admin):
        b = self.store.booking(bid) if bid else None
        if not b or (b["chat_id"] != chat and not admin):
            self.tg.send(chat, "Не нашёл такую бронь. Ваши брони: /list")
            return None
        return b

    # ---------- админы
    def admins_screen(self):
        rows = [f"{a} — главный (в .env на сервере)" for a in sorted(config.ADMIN_IDS)]
        extra = sorted(self.store.extra_admins() - set(config.ADMIN_IDS))
        rows += [f"{a}" for a in extra]
        kb = [[{"text": f"Убрать {a}", "callback_data": f"deladmin:{a}"}] for a in extra]
        text = "Админы бота:\n" + "\n".join(rows) + "\n\nДобавить: /addadmin ID"
        return text, ({"inline_keyboard": kb} if kb else None)

    def admins_command(self, chat, uid, cmd, args):
        if not self.is_owner(uid):
            return self.tg.send(chat, "Управлять админами может только главный админ.")
        if cmd == "/admins":
            text, kb = self.admins_screen()
            return self.tg.send(chat, text, reply_markup=kb)
        if not args:
            return self.tg.send(chat, f"Формат: {cmd} 123456789")
        who = args[0]
        if who.startswith("@"):
            target = self.store.chat_by_username(who)
            if not target:
                return self.tg.send(chat, f"Не знаю {who}: он ещё не присылал боту брони. "
                                          "Нужен числовой ID — человек может узнать его у @userinfobot.")
        elif who.isdigit():
            target = int(who)
        else:
            return self.tg.send(chat, f"Формат: {cmd} 123456789")
        if cmd == "/addadmin":
            self.add_admin(chat, target)
        else:
            self.remove_admin(chat, target)

    def add_admin(self, chat, target):
        if target in profile.admin_ids(self.store):
            return self.tg.send(chat, f"{target} уже админ.")
        self.store.set_extra_admins(self.store.extra_admins() | {target})
        menu = profile.admin_menu(self.tg, target)
        self.tg.send(target, "Вас сделали админом бота. Команды: /help")
        self.tg.send(chat, f"Добавил админа {target}." + (
            "" if menu else " Меню команд у него появится, когда он напишет боту /start."))

    def remove_admin(self, chat, target):
        if target in config.ADMIN_IDS:
            return self.tg.send(chat, "Главного админа через бота не убрать — он задан в .env на сервере.")
        if target not in self.store.extra_admins():
            return self.tg.send(chat, f"{target} и так не админ.")
        self.store.set_extra_admins(self.store.extra_admins() - {target})
        profile.admin_menu(self.tg, target, on=False)
        self.tg.send(chat, f"Убрал админа {target}.")

    # ---------- тестировщики
    def testers_command(self, chat, uid, cmd, args):
        if not self.is_owner(uid):
            return self.tg.send(chat, "Управлять тестировщиками может только главный админ.")
        ids = self.store.testers()
        if cmd == "/testers":
            return self.tg.send(chat, "Тестировщики (их брони не видны админам и не идут в /stats):\n"
                                + ("\n".join(str(i) for i in sorted(ids)) or "— нет —")
                                + "\n\nДобавить: /addtester ID\nУбрать: /deltester ID")
        who = args[0] if args else ""
        target = self.store.chat_by_username(who) if who.startswith("@") else (int(who) if who.isdigit() else None)
        if not target:
            return self.tg.send(chat, f"Формат: {cmd} 123456789")
        if cmd == "/addtester":
            self.store.set_testers(ids | {target})
            self.tg.send(chat, f"{target} — тестировщик. Его брони админам больше не показываются.")
        else:
            self.store.set_testers(ids - {target})
            self.tg.send(chat, f"{target} больше не тестировщик.")

    # ---------- «Мои брони»: экраны с кнопками
    def list_screen(self, chat):
        bs = self.store.user_bookings(chat, only_active=False)
        if not bs:
            return "Броней пока нет. Перешлите подтверждение брони: письмо, PDF или скриншот.", None
        bs = sorted(bs, key=lambda b: (b["status"] != "active", b["checkin"] or ""))[:30]
        kb = [[{"text": booking_label(b), "callback_data": f"b:{b['id']}"}] for b in bs]
        off = sum(1 for b in bs if b["status"] != "active")
        if off:
            kb.append([{"text": f"Удалить неактивные ({off})", "callback_data": "delinactive"}])
        if config.WEBAPP_URL:
            kb.append([{"text": "Открыть приложение", "web_app": {"url": config.WEBAPP_URL}}])
        return "Ваши брони. Нажмите на бронь, чтобы изменить её, перестать следить или удалить.", {"inline_keyboard": kb}

    def invite(self, chat):
        self.store.ensure_user(chat)
        q = referral.quota(self.store, chat)
        n, done = self.store.invited(chat)
        text = (f"Пригласите друга по ссылке. Когда он поставит на слежение первую бронь, "
                f"вам добавится {config.REFERRAL_BONUS} бесплатных отслеживания.\n\n"
                f"{referral.invite_link(self.store, chat)}")
        if not q["unlimited"]:
            text += f"\n\n{referral.left_text(q)}"
        if n:
            text += f"\nПо вашей ссылке пришло: {n}, добавили бронь: {done}."
        self.tg.send(chat, text, reply_markup={"inline_keyboard": [[
            {"text": "Поделиться ссылкой", "url": referral.share_link(self.store, chat)}]]})

    def inactive_ids(self, chat):
        return [b["id"] for b in self.store.user_bookings(chat, only_active=False) if b["status"] != "active"]

    def booking_screen(self, b):
        text = card({**dict(b), "price": b["paid_price"]}, b["id"])
        if b["best_seen_price"]:
            text += f"\n• лучшая найденная цена: {money(b['best_seen_price'], cur_of(b))}"
        text += f"\n\nСтатус: {STATUS[b['status']]}"
        if b["status"] == "active":
            row = [{"text": "Изменить", "callback_data": f"edit:{b['id']}"},
                   {"text": "Не следить", "callback_data": f"stop:{b['id']}"}]
        elif b["status"] == "stopped":
            row = [{"text": "Следить снова", "callback_data": f"resume:{b['id']}"}]
        else:
            row = []
        kb = [row] if row else []
        kb.append([{"text": "Удалить", "callback_data": f"del:{b['id']}"},
                   {"text": "Все брони", "callback_data": "list"}])
        return text, {"inline_keyboard": kb}

    def start_edit(self, chat, b):
        self.store.kv_set(f"edit:{chat}", b["id"])
        self.tg.send(chat, card({**dict(b), "price": b["paid_price"]}, b["id"]) + "\n\n" + FIX_HINT,
                     reply_markup=DONE_KB)

    def finish_edit(self, chat):
        self.store._q("DELETE FROM kv WHERE k=?", (f"edit:{chat}",))
        self.tg.send(chat, "Готово. Ваши брони: /list")

    def on_booking_button(self, cb, chat, mid, action, bid):
        b = self.store.booking(bid)
        if not b or (b["chat_id"] != chat and not self.is_admin(cb["from"]["id"])):
            return self.tg.answer_cb(cb["id"], "Бронь не найдена", True)
        if action == "edit":
            self.tg.answer_cb(cb["id"])
            return self.start_edit(chat, b)
        if action == "del":
            self.tg.answer_cb(cb["id"])
            warn = ("\n\nБот ещё следит за ней: цена может упасть до конца бесплатной отмены."
                    if b["status"] == "active" else "")
            return self.tg.edit_text(chat, mid, f"Удалить бронь {b['hotel']}?\nОна пропадёт из списка, "
                                                f"бот перестанет её проверять.{warn}",
                                     {"inline_keyboard": [[{"text": "Удалить", "callback_data": f"delok:{bid}"},
                                                           {"text": "Отмена", "callback_data": f"b:{bid}"}]]})
        if action == "delok":
            self.store.delete_bookings(b["chat_id"], [bid])
            self.tg.answer_cb(cb["id"], "Удалено")
            text, kb = self.list_screen(chat)
            return self.tg.edit_text(chat, mid, text, kb)
        if action == "stop" and b["status"] == "active":
            self.store.set_status(bid, "stopped")
            self.tg.answer_cb(cb["id"], "Больше не слежу")
        elif action == "resume" and b["status"] == "stopped":
            self.store.set_status(bid, "active")
            self.tg.answer_cb(cb["id"], "Снова слежу")
        else:
            self.tg.answer_cb(cb["id"])
        text, kb = self.booking_screen(self.store.booking(bid))
        self.tg.edit_text(chat, mid, text, kb)

    # ---------- buttons
    def on_callback(self, cb):
        chat = cb["message"]["chat"]["id"]
        mid = cb["message"]["message_id"]
        data = cb.get("data", "")
        if data == "confirm":
            d = self.store.get_draft(chat)
            if not d:
                return self.tg.answer_cb(cb["id"], "Черновик не найден, пришлите бронь заново", True)
            if d.get("non_refundable") and not d.get("cancel_until"):
                return self.tg.answer_cb(cb["id"], "Невозвратный тариф — следить за ценой нет смысла", True)
            miss = missing(d)
            if miss:
                return self.tg.answer_cb(cb["id"], "Не хватает: " + ", ".join(LABELS[k] for k in miss), True)
            if past_reason(d):
                return self.tg.answer_cb(cb["id"], past_reason(d), True)
            if not referral.can_start(self.store, chat):
                self.tg.answer_cb(cb["id"], "Бесплатные отслеживания закончились", True)
                return self.tg.send(chat, f"Бесплатные отслеживания закончились. Пригласите друга — когда он поставит "
                                          f"на слежение первую бронь, вам добавится {config.REFERRAL_BONUS}: /invite")
            # точный источник (API Яндекс Путешествий), иначе браузер, иначе ручная проверка
            conn = best_connector(self.registry, d, config.DEFAULT_CONNECTOR)
            bid = self.store.add_booking(chat, d.get("username") or cb["from"].get("username"), d, conn)
            self.store.drop_draft(chat)
            self.tg.answer_cb(cb["id"], "Принято")
            self.tg.edit_markup(chat, mid)
            cur = d.get("currency") or "RUB"
            least = rub(config.MIN_DROP_RUB) if cur == "RUB" else f"{config.MIN_DROP_PCT} %"
            test = self.store.is_tester(chat)
            friend = referral.tracking_started(self.store, chat)
            left = referral.left_text(referral.quota(self.store, chat))
            self.tg.send(chat, f"Слежу за ценой. Напишу, если подешевеет хотя бы на {least}. "
                               f"Слежу до {ru_date(d['cancel_until'])}, пока действует бесплатная отмена."
                         + (f"\n\n{left}" if left else "")
                         + ("\n\n🧪 Тестовая бронь: админам не показываю." if test else ""))
            if friend:
                fq = referral.quota(self.store, friend)
                self.tg.send(friend, f"Друг, которого вы пригласили, начал следить за ценой брони. "
                                     f"Вам добавлено {config.REFERRAL_BONUS} бесплатных отслеживания."
                             + (f"\n{referral.left_text(fq)}" if not fq["unlimited"] else ""))
            if not test:
                self.notify_admins(f"➕ Новая бронь #{bid} от @{d.get('username') or chat}\n" + card(d, bid))
            self.spawn(self.tracker.check_one, self.store.booking(bid))  # первая проверка сразу
        elif data.startswith("deladmin:"):
            if not self.is_owner(cb["from"]["id"]):
                return self.tg.answer_cb(cb["id"], "Только для главного админа", True)
            self.tg.answer_cb(cb["id"])
            self.remove_admin(chat, int(data.split(":")[1]))
            text, kb = self.admins_screen()
            self.tg.edit_text(chat, mid, text, kb)
        elif data == "list":
            self.tg.answer_cb(cb["id"])
            text, kb = self.list_screen(chat)
            self.tg.edit_text(chat, mid, text, kb)
        elif data == "done":
            self.tg.answer_cb(cb["id"])
            self.tg.edit_markup(chat, mid)
            self.finish_edit(chat)
        elif data in ("delinactive", "delinactiveok"):
            ids = self.inactive_ids(chat)
            if not ids:
                self.tg.answer_cb(cb["id"], "Неактивных броней нет")
            elif data == "delinactive":
                self.tg.answer_cb(cb["id"])
                n = len(ids)
                return self.tg.edit_text(chat, mid, f"Удалить {n} {plural(n, 'неактивную бронь', 'неактивные брони', 'неактивных броней')}?\n"
                                                    "Это брони, за которыми бот больше не следит. Они пропадут из списка.",
                                         {"inline_keyboard": [[{"text": f"Удалить {n}", "callback_data": "delinactiveok"},
                                                               {"text": "Отмена", "callback_data": "list"}]]})
            else:
                done = self.store.delete_bookings(chat, ids)
                self.tg.answer_cb(cb["id"], f"Удалено: {len(done)}")
            text, kb = self.list_screen(chat)
            self.tg.edit_text(chat, mid, text, kb)
        elif re.fullmatch(r"(b|edit|stop|resume|del|delok):\d+", data):
            action, bid = data.split(":")
            self.on_booking_button(cb, chat, mid, action, int(bid))
        elif data == "cancel":
            self.store.drop_draft(chat)
            self.tg.answer_cb(cb["id"], "Отменено")
            self.tg.edit_markup(chat, mid)
        elif data.startswith("rebooked:"):
            _, bid, price = data.split(":")
            b = self.store.booking(int(bid))
            if b and b["chat_id"] == chat and b["paid_price"] > int(price):
                self.store.add_saving(b["id"], b["paid_price"], int(price))
                self.store.update(b["id"], paid_price=int(price), notified_price=None)
                self.tg.edit_markup(chat, mid)
                self.tg.send(chat, f"Экономия {money(b['paid_price'] - int(price), cur_of(b))}. "
                                   f"Дальше слежу от новой цены {money(int(price), cur_of(b))}.\n"
                                   f"Если у новой брони другой срок бесплатной отмены, поправьте его.",
                             reply_markup={"inline_keyboard": [[{"text": "Изменить бронь",
                                                                 "callback_data": f"edit:{b['id']}"}]]})
                self.notify_admins(f"💰 #{b['id']} перебронировали: {money(b['paid_price'], cur_of(b))} → {money(int(price), cur_of(b))}")
            self.tg.answer_cb(cb["id"])
        elif data.startswith("skip:"):
            self.tg.edit_markup(chat, mid)
            self.tg.answer_cb(cb["id"], "Ок, продолжаю следить")
        else:
            self.tg.answer_cb(cb["id"])
