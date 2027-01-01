"""Суммы и валюты броней: форматирование и порог «заметного» снижения."""
from . import config


def rub(x):
    return f"{x:,}".replace(",", " ") + " ₽"


SYMBOLS = {"RUB": "₽", "EUR": "€", "USD": "$", "GBP": "£", "PLN": "zł", "AZN": "₼", "TRY": "₺",
           "KZT": "₸", "GEL": "₾", "THB": "฿"}


def money(x, currency=None):
    """«84 600 ₽», «279 zł», «2 324 AED» — сумма в валюте брони."""
    cur = currency or "RUB"
    return f"{x:,}".replace(",", " ") + " " + SYMBOLS.get(cur, cur)


def cur_of(b):
    try:
        return b["currency"] or "RUB"
    except (KeyError, IndexError):
        return "RUB"


def significant(paid, price, currency="RUB"):
    """Заметное снижение: на MIN_DROP_PCT % и (для рублей) хотя бы на MIN_DROP_RUB ₽.
    Для других валют рублёвый порог не применим — только проценты."""
    drop = paid - price
    by_rub = drop >= config.MIN_DROP_RUB if (currency or "RUB") == "RUB" else drop > 0
    return by_rub and drop * 100 >= paid * config.MIN_DROP_PCT
