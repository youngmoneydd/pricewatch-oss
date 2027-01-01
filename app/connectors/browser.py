"""Автопроверка: открывает страницу отеля в браузере на даты брони и ищет цену того же номера.

Чтобы не прислать клиенту ложную «скидку», работает в двух режимах (BROWSER_TRUST в .env):
  0 (по умолчанию) — полуавтомат. Цена не упала → записывается сама, админа не трогаем.
     Цена упала заметно → админу приходит скриншот страницы и готовая команда
     «/price N 139900» для подтверждения. Клиенту пишем только после неё.
  1 — полный автомат: если номер найден уверенно, клиенту пишем сразу.
Ошибка, капча, «цену не нашёл» или «номер из брони не нашёл» → бронь уходит на обычную ручную проверку.
Островок: цены берутся из JSON с тарифами, который загружает сама страница (см. find_price_ostrovok).
"""
import logging
import re
from urllib.parse import urlsplit, urlunsplit

from .. import config
from .. import llm, quiet
from ..browser import BrowserError, agent, fetch, with_dates
from ..pricefind import booking_meal, find_price, find_price_llm, find_price_ostrovok, meal_note, nights
from .base import Pending, PriceConnector, PriceResult


from ..money import cur_of, money, significant  # noqa: E402

log = logging.getLogger("browser")

# Сайты, которые закрыты от автоматических проверок (капча). Их брони сразу проверяются вручную.
# Проверено tools/site_probe.py: Яндекс отвечает капчей, Авито блокирует по IP,
# правила Airbnb запрещают автоматический сбор данных.
MANUAL_ONLY = {"travel.yandex": "Яндекс Путешествия", "avito.ru": "Авито", "airbnb.": "Airbnb"}

# Где нейросеть ищет отель, если ссылки в брони нет (или площадка закрыта от автопроверки)
SEARCH_SITES = {
    "Островок": "https://ostrovok.ru/", "Островок Командировки": "https://ostrovok.ru/",
    "Отелло": "https://otello.ru/", "101Hotels": "https://101hotels.com/", "Booking": "https://www.booking.com/",
    "Суточно": "https://sutochno.ru/", "Твил": "https://tvil.ru/", "Agoda": "https://www.agoda.com/ru-ru/",
}
RUSSIA_FIRST = ["https://ostrovok.ru/", "https://otello.ru/"]
ABROAD_FIRST = ["https://www.booking.com/", "https://ostrovok.ru/"]
# Так выглядит ссылка на страницу одного отеля, а не на поиск или список
HOTEL_PAGE = re.compile(r"/hotels?/|/\d{4,}|\.html|/rooms?/|mid\d+", re.I)


def _get(b, k):
    try:
        return b[k]
    except (KeyError, IndexError):
        return None


def _closed(url, platform):
    return any(host in (url or "") or platform == name for host, name in MANUAL_ONLY.items())


def _site_name(url):
    host = (urlsplit(url or "").hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


class BrowserConnector(PriceConnector):
    name = "browser"
    title = "Автопроверка в браузере (страница отеля на даты брони)"

    def __init__(self, notify_admins, send_admin_file=None, fetcher=fetch, agent_runner=agent, store=None):
        self.notify_admins = notify_admins
        self.send_admin_file = send_admin_file or (lambda *a, **k: None)
        self.fetch = fetcher
        self.agent = agent_runner
        self.store = store  # куда запомнить найденную нейросетью ссылку

    def found_url(self, b):
        """Ссылка, которую нейросеть уже нашла для этой брони раньше."""
        if self.store is None or not _get(b, "id"):
            return None
        return self.store.kv_get(f"found_url:{b['id']}")

    def remember_url(self, b, url):
        if self.store is not None and _get(b, "id"):
            self.store.kv_set(f"found_url:{b['id']}", url or "")

    def can_handle(self, b):
        url, platform = _get(b, "url"), _get(b, "platform")
        if url and not _closed(url, platform):
            return True
        # ссылки нет или сайт закрыт — нейросеть найдёт отель на другом сайте по названию и адресу
        return bool(llm.enabled() and config.LLM_AGENT and _get(b, "hotel") and (_get(b, "city") or _get(b, "address")))

    # ---------- 1. найти отель, если ссылки нет

    def search_sites(self, b):
        platform, url = _get(b, "platform"), _get(b, "url")
        sites = []
        if platform in SEARCH_SITES and not _closed(url, platform):
            sites.append(SEARCH_SITES[platform])
        sites += RUSSIA_FIRST if (_get(b, "currency") or "RUB") == "RUB" else ABROAD_FIRST
        return list(dict.fromkeys(sites))[:2]

    def find_url(self, b):
        where = _get(b, "address") or _get(b, "city")
        goal = (f"Найди на этом сайте страницу отеля «{b['hotel']}» ({where}). Воспользуйся поиском сайта: "
                f"введи название отеля и город, выбери этот отель в подсказках или в результатах и открой его страницу. "
                f"Даты, если сайт спросит: {b['checkin']} — {b['checkout']}, гостей {_get(b, 'guests') or 2}. "
                f"done — когда открыта страница именно этого отеля (название и город совпадают). "
                f"fail — если такого отеля на сайте нет.")
        tried = []
        for start in self.search_sites(b):
            tried.append(_site_name(start))
            try:
                page = self.agent(start, lambda snap: llm.agent_step(goal, snap), max_steps=14)
            except BrowserError as e:
                log.info("бронь #%s: поиск на %s не удался: %s", _get(b, "id"), start, e)
                continue
            parts = urlsplit(page.final_url)
            url = urlunsplit(parts._replace(query="", fragment=""))
            if not HOTEL_PAGE.search(parts.path):
                continue
            r = llm.check_page(page.text, b, nights(b), meal_note(booking_meal(b)), _site_name(url))
            if r and r.get("hotel_matches") is True:
                return url
        raise RuntimeError(f"автопоиск: не нашёл «{b['hotel']}» на {', '.join(tried) or 'сайтах'}")

    # ---------- 2 и 4. цена: правила, затем нейросеть по тексту и скриншоту со сверкой условий

    def evaluate(self, page, b, url):
        f = find_price_ostrovok(page.json, b) or find_price(page.text, b)
        if not llm.enabled() or f.sold_out or f.confidence == "high":
            return f
        g = find_price_llm(page.text, b, page.screenshot, page.price_ys, _site_name(url))
        if not g:
            return f
        if g.hotel_ok is False:
            return g
        if f.price is not None and g.price == f.price and g.confidence == "high":
            f.confidence, f.hotel_ok = "high", True  # правила и нейросеть сошлись, условия сверены
            f.note += "; " + g.note
        elif g.price is not None and (f.price is None or f.confidence == "low" or g.confidence == "high"):
            f = g
        elif g.sold_out and f.price is None:
            f = g
        elif g.price is None and g.note and f.price is not None:
            f.note += "; " + g.note  # например, «у найденного тарифа нет бесплатной отмены»
            if "другой вариант" in g.note or "а в брони" in g.note:
                f.confidence = "low"
        elif f.price is not None and g.price is not None and g.price != f.price:
            f.note += f"; нейросеть видит другую цену: {g.price}"
        return f

    # ---------- 3. выставить даты, если сайт не подставил их из ссылки

    def with_agent_dates(self, url, b):
        goal = (f"Это страница отеля. Выставь даты: заезд {b['checkin']}, выезд {b['checkout']}, "
                f"взрослых {_get(b, 'guests') or 2}, и покажи доступные номера с ценами "
                f"(кнопки вроде «Найти», «Показать цены», «Выбрать номер»). "
                f"done — когда на странице видны номера и цены на эти даты. fail — если сайт не даёт выбрать даты.")
        return self.agent(url, lambda snap: llm.agent_step(goal, snap), max_steps=12)

    def check(self, b):
        cur = cur_of(b)
        url, platform = _get(b, "url"), _get(b, "platform")
        searched = not url or _closed(url, platform)
        new_find = False
        if searched:
            # своя ссылка брони не годится (нет её или сайт закрыт) — ищем отель по названию и адресу
            url = self.found_url(b)
            if not url:
                url, new_find = self.find_url(b), True
        page_url = with_dates(url, platform, b["checkin"], b["checkout"], _get(b, "guests"), cur)
        page = self.fetch(page_url, capture_json=True)
        f = self.evaluate(page, b, url)
        agent_note = ""
        if f.price is None and not f.sold_out and f.hotel_ok is not False and llm.enabled() and config.LLM_AGENT:
            try:
                page2 = self.with_agent_dates(page_url, b)
                f2 = self.evaluate(page2, b, url)
                if f2.price is not None or f2.sold_out:
                    page, f, page_url = page2, f2, page2.final_url or page_url
                    agent_note = " (даты на сайте выставила нейросеть)"
            except BrowserError as e:
                log.info("бронь #%s: агент не выставил даты: %s", _get(b, "id"), e)
        if f.hotel_ok is False:
            if searched:
                self.remember_url(b, None)  # нашли не тот отель — в следующий раз ищем заново
            raise RuntimeError(f"автопроверка: на странице другой отель, проверьте ссылку ({page_url})")
        if new_find:
            self.remember_url(b, url)
            self.notify_admins(f"🔎 Бронь #{b['id']}: нейросеть нашла отель «{b['hotel']}» на {_site_name(url)}\n{url}\n"
                               f"Если это не тот отель: /connector {b['id']} manual")
        if searched and _site_name(SEARCH_SITES.get(platform, "")) != _site_name(url):
            # цена с другого сайта, чем бронь: сравнивать можно, но «подешевело» подтверждает админ
            if f.confidence == "high":
                f.confidence = "medium"
            f.note += f"; цена на {_site_name(url)}"
        f.note += agent_note

        if f.sold_out:
            return PriceResult(price=None, available=False, url=page_url, note=f.note)
        if f.price is None:
            raise RuntimeError(f"автопроверка: {f.note} ({page_url})")
        if f.confidence == "low":
            # тот же номер не нашли — цена с чужого номера (а то и чужого отеля из «похожих»)
            # не годится ни для записи, ни для «подешевело»
            raise RuntimeError(f"автопроверка: номер из брони на странице не нашёл, "
                               f"ближайшая цена {money(f.price, cur)} — проверьте вручную ({page_url})")

        url = page_url
        res = PriceResult(price=f.price, url=url, note=f"автопроверка: {f.note}")
        drop = significant(b["paid_price"], f.price, cur)
        already = b["notified_price"] is not None and f.price >= b["notified_price"]
        if not drop or already:
            return res  # ничего не сообщаем клиенту — можно записать без человека
        if config.BROWSER_TRUST and f.confidence == "high":
            return res
        if quiet.active():
            return res  # тестовая бронь: тестировщик сразу видит уведомление, админа не спрашиваем

        # заметное снижение, но уверенности мало (или полуавтомат) — спросить админа
        self.notify_admins(
            f"🤖 Автопроверка брони #{b['id']}: похоже, подешевело\n"
            f"{b['hotel']} · {b['room'] or 'номер не указан'}\n"
            f"Было {money(b['paid_price'], cur)} → нашёл {money(f.price, cur)} (−{money(b['paid_price'] - f.price, cur)})\n"
            f"Уверенность: {f.confidence} — {f.note}\n\n"
            f"Откуда взял:\n{f.snippet[:600]}\n\n{url}\n\n"
            f"Всё верно → /price {b['id']} {f.price} {url}\n"
            f"Цена другая → /price {b['id']} <цена>"
        )
        if page.screenshot:
            self.send_admin_file(f"booking{b['id']}.jpg", page.screenshot, f"Страница для брони #{b['id']}")
        raise Pending()
