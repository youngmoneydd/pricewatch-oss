"""Реестр коннекторов. Чтобы добавить новый способ проверки цены:

1. Создай файл app/connectors/<имя>.py с классом-наследником PriceConnector.
2. Зарегистрируй его в build_registry() ниже.
3. Выбери его по умолчанию (DEFAULT_CONNECTOR в .env) или для конкретной брони
   командой /connector <id брони> <имя>.

Если автоматический коннектор вернул ошибку, бронь уходит в ручную проверку.
"""
from .base import PriceConnector, PriceResult, Pending  # noqa: F401
from .browser import BrowserConnector
from .manual import ManualConnector
from .yandex import YandexTravelConnector


def build_registry(notify_admins, send_admin_file=None, store=None):
    connectors = [
        ManualConnector(notify_admins),
        BrowserConnector(notify_admins, send_admin_file, store=store),
        YandexTravelConnector(notify_admins, store=store),
        # сюда добавляются точные парсеры площадок, например: OstrovokConnector()
    ]
    return {c.name: c for c in connectors}


# Точные источники цены важнее браузера: если такой подходит брони, берём его
PREFERRED = ["yandex"]


def best_connector(registry, b, default):
    for name in PREFERRED:
        c = registry.get(name)
        if c and c.can_handle(b):
            return name
    c = registry.get(default)
    return default if c and c.can_handle(b) else "manual"
