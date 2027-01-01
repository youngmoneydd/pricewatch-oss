"""Ручной коннектор: бот присылает админу задание «проверь цену брони #N»,
админ отвечает /price N 21500 (или /soldout N). Нужен на старте и как запасной
вариант, когда автоматический коннектор не справился."""
from ..browser import with_dates
from ..money import cur_of, money
from .base import PriceConnector, Pending


class ManualConnector(PriceConnector):
    name = "manual"
    title = "Ручная проверка"

    def __init__(self, notify_admins):
        self.notify_admins = notify_admins  # callable(text)

    def check(self, b):
        price = money(b["paid_price"], cur_of(b))
        link = with_dates(b["url"], b["platform"], b["checkin"], b["checkout"], b["guests"], cur_of(b)) \
            if b["url"] else "ссылки нет — найди отель на площадке"
        self.notify_admins(
            f"Проверь цену, бронь #{b['id']}\n"
            f"{b['platform'] or '?'} · {b['hotel']}\n"
            f"Адрес: {b['address'] or b['city'] or 'не указан'}\n"
            f"Номер: {b['room'] or 'не указан'} · гостей: {b['guests'] or '?'}\n"
            f"{b['checkin']} → {b['checkout']}\n"
            f"Оплачено: {price} · отмена до {b['cancel_until']}\n"
            f"{link}\n\n"
            f"Ответь: /price {b['id']} <цена>  или  /soldout {b['id']}"
        )
        raise Pending()
