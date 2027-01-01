"""Слежение за конкретными бронями.

Для каждой активной брони раз в CHECK_EVERY_HOURS вызывается её коннектор.
Если цена того же номера упала заметно, человеку уходит сообщение со ссылкой
и сроком бесплатной отмены. Слежение само прекращается, когда прошёл срок
бесплатной отмены или наступила дата заезда.
"""
import logging
from datetime import date

from . import config, quiet
from .money import cur_of, money, rub, significant  # noqa: F401 (rub, money — для bot.py)
from .connectors import Pending, PriceResult

log = logging.getLogger("tracker")


def ru_date(iso):
    if not iso:
        return "?"
    y, m, d = iso.split("-")
    return f"{d}.{m}.{y}"


class Tracker:
    def __init__(self, store, registry, tg):
        self.store = store
        self.registry = registry
        self.tg = tg

    def is_significant(self, paid, price, currency="RUB"):
        return significant(paid, price, currency)

    def expire_if_needed(self, b, today=None):
        today = (today or date.today()).isoformat()
        reason = None
        if b["checkin"] and b["checkin"] <= today:
            reason = "наступила дата заезда"
        elif b["cancel_until"] and b["cancel_until"] < today:
            reason = "закончилась бесплатная отмена"
        if reason:
            self.store.set_status(b["id"], "expired")
            self.tg.send(b["chat_id"],
                         f"Больше не слежу за бронью {b['hotel']}: {reason}.")
            return True
        return False

    def run_due(self):
        for b in self.store.due_bookings():
            if self.expire_if_needed(b):
                continue
            self.check_one(b)

    def check_one(self, b):
        # тестовая бронь: проверяем как обычно, но админам ничего не уходит
        with quiet.scope(self.store.is_tester(b["chat_id"])):
            return self._check_one(b)

    def _check_one(self, b):
        self.store.schedule_next(b["id"], config.CHECK_EVERY_HOURS)
        conn = self.registry.get(b["connector"]) or self.registry["manual"]
        # появился точный источник цены (например, подключили API Яндекс Путешествий) — переходим на него
        from .connectors import PREFERRED
        for name in PREFERRED:
            better = self.registry.get(name)
            if better and conn.name != name and better.can_handle(b):
                log.info("бронь #%s: проверяю через %s", b["id"], name)
                self.store.update(b["id"], connector=name)
                conn = better
                break
        if conn.name != "manual" and not conn.can_handle(b):
            # например, бронь с сайта, закрытого от автопроверки: молча переводим на ручную
            log.info("бронь #%s: %s не подходит, проверка вручную", b["id"], conn.name)
            self.store.update(b["id"], connector="manual")
            conn = self.registry["manual"]
        try:
            res = conn.check(b)
        except Pending:
            return None
        except Exception as e:  # автоматика упала — отдаём человеку
            log.exception("connector %s failed for #%s", conn.name, b["id"])
            self.store.add_check(b["id"], None, True, conn.name, f"ошибка: {e}"[:300])
            if conn.name != "manual":
                manual = self.registry["manual"]
                manual.notify_admins(f"⚠️ Автопроверка брони #{b['id']} не сработала: {str(e)[:300]}\n"
                                     f"Ниже — задание на ручную проверку.")
                try:
                    self.registry["manual"].check(b)
                except Pending:
                    pass
            return None
        return self.submit_result(b["id"], res, conn.name)

    def submit_result(self, bid, res: PriceResult, source):
        """Сюда приходит результат любого коннектора (сразу или позже, как у ручного)."""
        b = self.store.booking(bid)
        if not b:
            return "Нет такой брони"
        self.store.add_check(bid, res.price, res.available, source, res.note)
        if not res.available or res.price is None:
            return f"#{bid}: записал — номера нет в продаже."

        paid, cur = b["paid_price"], cur_of(b)
        if not self.is_significant(paid, res.price, cur):
            diff = res.price - paid
            sign = "+" if diff >= 0 else "−"
            return f"#{bid}: {money(res.price, cur)} ({sign}{money(abs(diff), cur)}), не сообщаю — ниже порога."
        if b["notified_price"] is not None and res.price >= b["notified_price"]:
            return f"#{bid}: {money(res.price, cur)}, о такой цене уже сообщал."

        self.store.update(bid, notified_price=res.price)
        drop = paid - res.price
        link = res.url or b["url"]
        text = (
            f"Номер подешевел на {money(drop, cur)}\n\n"
            f"{b['hotel']}" + (f" · {b['room']}" if b["room"] else "") + "\n"
            f"{ru_date(b['checkin'])} – {ru_date(b['checkout'])}\n"
            f"Было: {money(paid, cur)}\n"
            f"Сейчас: {money(res.price, cur)}\n"
            + (f"{res.note}\n" if res.note else "")
            + (f"\n{link}\n" if link else "")
            + f"\nЗабронируйте заново по новой цене (тоже с бесплатной отменой), "
            f"потом отмените старую бронь. Бесплатно — до {ru_date(b['cancel_until'])}."
        )
        kb = {"inline_keyboard": [[
            {"text": "Перебронировал(а)", "callback_data": f"rebooked:{bid}:{res.price}"},
            {"text": "Не буду", "callback_data": f"skip:{bid}"},
        ]]}
        self.tg.send(b["chat_id"], text, reply_markup=kb)
        return f"#{bid}: {money(res.price, cur)} — отправил уведомление (−{money(drop, cur)})."
