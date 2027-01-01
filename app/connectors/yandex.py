"""Цены через партнёрское API Яндекс Путешествий (White Label) — без браузера и без капчи.

https://yandex.ru/dev/travel-partners-api/doc/ru/
  GET /hotels/suggest/?query=…           — найти отель по названию и городу → hotel_id
  GET /hotels/hotel/offers/?hotel_id=…&checkin_date=…&checkout_date=…&adults=…
                                         — номера и тарифы на даты (polling: ждём complete=true)
Заголовок: Authorization: OAuth <токен>. Токен выдаётся партнёрам Яндекс Путешествий на год
(логин нужно добавить в whitelist через поддержку), кладётся в .env: YANDEX_TRAVEL_TOKEN.

Как и автопроверка в браузере: цену берём только у того же номера, с тем же питанием и с
бесплатной отменой; заметное снижение без полной уверенности идёт админу на подтверждение.
"""
import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from .. import config, quiet
from ..money import cur_of, money, significant
from ..pricefind import _match, _words, booking_meal, meal_note
from .base import Pending, PriceConnector, PriceResult

log = logging.getLogger("yandex")

MEALS = {"RO": "nomeal", "BB": "breakfast", "HB": "half-board", "FB": "full-board", "AI": "all-inclusive"}


def _get(b, k):
    try:
        return b[k]
    except (KeyError, IndexError):
        return None


class YandexTravelError(RuntimeError):
    pass


class YandexTravel:
    """Клиент API. opener — для тестов."""

    def __init__(self, token=None, base=None, opener=None, sleep=time.sleep):
        self.token = token if token is not None else config.YANDEX_TRAVEL_TOKEN
        self.base = (base or config.YANDEX_TRAVEL_API).rstrip("/")
        self.open = opener or urllib.request.build_opener(urllib.request.ProxyHandler({})).open
        self.sleep = sleep

    def call(self, path, **params):
        params = {k: v for k, v in params.items() if v not in (None, "")}
        if config.YANDEX_TRAVEL_CLID:
            params.setdefault("affiliate_clid", config.YANDEX_TRAVEL_CLID)
        url = f"{self.base}/{path.strip('/')}/?{urllib.parse.urlencode(params)}"
        req = urllib.request.Request(url, headers={"Authorization": f"OAuth {self.token}",
                                                   "Content-Type": "application/json"})
        try:
            with self.open(req, timeout=30) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            hint = {401: "токен не принят: истёк или логин не добавлен в whitelist",
                    403: "нет доступа к этому методу — напишите в поддержку Яндекс Путешествий",
                    429: "слишком много запросов"}.get(e.code, "")
            raise YandexTravelError(f"Яндекс Путешествия ответили {e.code}{': ' + hint if hint else ''}")
        except (OSError, ValueError) as e:
            raise YandexTravelError(f"Яндекс Путешествия недоступны: {e}")

    def suggest(self, query, limit=10):
        return self.call("hotels/suggest", query=query[:200], hotel_limit=limit, region_limit=1).get("hotels") or []

    def offers(self, hotel_id, checkin, checkout, adults, attempts=8, pause=2.5):
        """Номера и тарифы. API ищет предложения постепенно — спрашиваем, пока не ответит complete."""
        data = {}
        for i in range(attempts):
            data = self.call("hotels/hotel/offers", hotel_id=hotel_id, checkin_date=checkin,
                             checkout_date=checkout, adults=adults or 2)
            if data.get("complete"):
                break
            self.sleep(pause)
        return data


def pick_hotel(candidates, b):
    """Из подсказок выбрать отель брони: совпадение названия и города/адреса. None — не уверены."""
    name_words = _words(b["hotel"])
    place = " ".join(filter(None, [_get(b, "city"), _get(b, "address")])).lower()
    best, best_score = None, 0.0
    for c in candidates:
        n = _match(name_words, c.get("name") or "") if name_words else 0.0
        desc = (c.get("description") or "").lower()
        city = (_get(b, "city") or "").lower()
        in_place = bool(city and city in desc) or any(w in desc for w in _words(place) if len(w) > 4)
        score = n + (0.5 if in_place else 0)
        if score > best_score:
            best, best_score = c, score
    # название совпало хорошо и место подтверждено — или название совпало полностью
    return best if best and best_score >= 1.0 else None


def pick_offer(data, b):
    """Лучший тариф того же номера: (цена, уверенность, пояснение, booking_url) или None."""
    want_meal, room_words = booking_meal(b), _words(_get(b, "room"))
    need_free = bool(_get(b, "cancel_until"))
    found = []
    for room in data.get("rooms") or []:
        rname = room.get("name") or ""
        for o in room.get("offers") or []:
            price = (o.get("price") or {}).get("value")
            if not price:
                continue
            label = rname or o.get("name") or ""
            same_room = _match(room_words, label) >= 0.67 if room_words else None
            meal = MEALS.get((o.get("meal_type") or {}).get("id"))
            refund = (o.get("cancellation") or {}).get("refund_type")
            found.append({"price": int(price), "room": label, "same_room": same_room, "meal": meal,
                          "free": refund == "FULLY_REFUNDABLE", "url": o.get("booking_url")})
    if not found:
        return None
    ok = [f for f in found if (not need_free or f["free"]) and (not want_meal or f["meal"] == want_meal)]
    same = [f for f in ok if f["same_room"]]
    if same:
        f = min(same, key=lambda x: x["price"])
        conf = "high" if want_meal and room_words else "medium"
        return f["price"], conf, f"тот же номер «{f['room']}», {meal_note(f['meal'])}, бесплатная отмена", f["url"]
    if ok and not room_words:
        f = min(ok, key=lambda x: x["price"])
        return f["price"], "medium", f"номер в брони не указан; «{f['room']}», {meal_note(f['meal'])}", f["url"]
    if ok:
        f = min(ok, key=lambda x: x["price"])
        return f["price"], "low", f"номер из брони не нашёл; похожий «{f['room']}»", f["url"]
    return None


class YandexTravelConnector(PriceConnector):
    name = "yandex"
    title = "API Яндекс Путешествий (партнёрский доступ)"

    def __init__(self, notify_admins, store=None, client=None):
        self.notify_admins = notify_admins
        self.store = store
        self.client = client

    def api(self):
        return self.client or YandexTravel()

    def can_handle(self, b):
        if not config.YANDEX_TRAVEL_TOKEN and self.client is None:
            return False
        url, platform = _get(b, "url") or "", _get(b, "platform") or ""
        return "travel.yandex" in url or platform == "Яндекс Путешествия"

    def hotel_id(self, b):
        key = f"yandex_hotel:{_get(b, 'id')}"
        if self.store is not None and _get(b, "id"):
            cached = self.store.kv_get(key)
            if cached:
                return cached
        query = " ".join(filter(None, [b["hotel"], _get(b, "city")]))
        found = pick_hotel(self.api().suggest(query), b)
        if not found:
            raise RuntimeError(f"Яндекс Путешествия: не нашёл «{b['hotel']}» по названию и городу — проверьте вручную")
        if self.store is not None and _get(b, "id"):
            self.store.kv_set(key, found["hotel_id"])
        return found["hotel_id"]

    def check(self, b):
        cur = cur_of(b)
        if cur != "RUB":
            raise RuntimeError("Яндекс Путешествия показывают цены только в рублях, а бронь в " + cur)
        hid = self.hotel_id(b)
        data = self.api().offers(hid, b["checkin"], b["checkout"], _get(b, "guests"))
        if not (data.get("rooms") or []):
            return PriceResult(price=None, available=False, note="Яндекс Путешествия: на эти даты предложений нет")
        got = pick_offer(data, b)
        if not got:
            raise RuntimeError("Яндекс Путешествия: нет тарифа с тем же питанием и бесплатной отменой — проверьте вручную")
        price, conf, note, url = got
        if conf == "low":
            raise RuntimeError(f"Яндекс Путешествия: {note}, {money(price, cur)} — проверьте вручную")
        res = PriceResult(price=price, url=url or _get(b, "url"), note=f"Яндекс Путешествия: {note}")
        drop = significant(b["paid_price"], price, cur)
        already = _get(b, "notified_price") is not None and price >= b["notified_price"]
        if not drop or already or (config.BROWSER_TRUST and conf == "high") or quiet.active():
            return res
        self.notify_admins(
            f"🤖 Яндекс Путешествия, бронь #{b['id']}: похоже, подешевело\n"
            f"{b['hotel']} · {_get(b, 'room') or 'номер не указан'}\n"
            f"Было {money(b['paid_price'], cur)} → нашёл {money(price, cur)}\n"
            f"Уверенность: {conf} — {note}\n\n"
            f"Всё верно → /price {b['id']} {price}\nЦена другая → /price {b['id']} <цена>")
        raise Pending()


def diagnose():
    """Проверка доступа: python -m app.connectors.yandex"""
    if not config.YANDEX_TRAVEL_TOKEN:
        print("!! YANDEX_TRAVEL_TOKEN не задан. Задайте разрешённый партнёрский токен в .env")
        return False
    api = YandexTravel()
    try:
        hotels = api.suggest("Марриотт Москва Гранд", limit=3)
        print("ок 1. Поиск отелей работает:", ", ".join(f"{h.get('name')} ({h.get('hotel_id')})" for h in hotels) or "пусто")
        hid = hotels[0]["hotel_id"] if hotels else "1019057204"
        from datetime import date, timedelta
        d1 = date.today() + timedelta(days=30)
        data = api.offers(hid, d1.isoformat(), (d1 + timedelta(days=2)).isoformat(), 2)
        n = sum(len(r.get("offers") or []) for r in data.get("rooms") or [])
        print(f"ок 2. Цены отеля на {d1:%d.%m}: номеров {len(data.get('rooms') or [])}, тарифов {n}")
        return True
    except YandexTravelError as e:
        print("!!", e)
        return False


if __name__ == "__main__":
    raise SystemExit(0 if diagnose() else 1)
