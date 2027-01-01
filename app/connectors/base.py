"""Интерфейс «ручки» проверки цены.

Любой способ узнать текущую цену (ручная проверка, парсер сайта, API партнёрки,
сервис-агрегатор и т.д.) оформляется как класс-наследник PriceConnector.
Бот не знает, КАК проверяется цена: он просто вызывает connector.check(booking).
"""
from dataclasses import dataclass
from typing import Optional


@dataclass
class PriceResult:
    price: Optional[int]          # текущая цена за весь срок, ₽. None — не нашли
    available: bool = True        # False — такого номера на эти даты больше нет
    url: Optional[str] = None     # куда отправить человека перебронировать
    note: Optional[str] = None    # пояснение (тариф, условия отмены и т.п.)


class Pending(Exception):
    """Коннектор принял задачу, но ответ придёт позже (например, ручная проверка).
    Результат потом передаётся через Tracker.submit_result()."""


class PriceConnector:
    name = "base"
    title = "Базовый"

    def can_handle(self, booking) -> bool:
        """Подходит ли коннектор для этой брони (по площадке, наличию ссылки и т.п.)."""
        return True

    def check(self, booking) -> PriceResult:
        """Вернуть текущую цену того же номера на те же даты,
        либо выбросить Pending, если ответ будет асинхронным."""
        raise NotImplementedError
