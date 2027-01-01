"""Найти на странице отеля цену того же номера, что в брони.

Работает по видимому тексту страницы, поэтому не зависит от вёрстки конкретного сайта:
1. ищем строку с названием номера из брони (совпадение слов);
2. берём цены ниже неё, до следующего похожего на номер заголовка;
3. предпочитаем цены рядом со словами «бесплатная отмена» — бронь у человека именно такая;
4. отбрасываем явно не те суммы (меньше 40% или больше 160% от оплаченного).
   Если сайт показывает цену за ночь, умножаем на число ночей.
5. питание должно совпадать с бронью: тариф с завтраком и без — разные цены.
   Питание в брони не знаем → цену находим, но уверенность не выше medium (решает админ).
"""
import re
from dataclasses import dataclass
from datetime import date

from . import llm
from .parser import MEALS, MONEY_RE, find_meal, meal_kind, money_value

STOP = {"номер", "номера", "комната", "room", "with", "and", "для", "или", "двухместный",
        "одноместный", "кровать", "кроватью", "кроватями", "вид", "видом", "the"}
FREE_CANCEL = re.compile(r"бесплатн\w*\s+отмен|отмена\s+бесплатн|без\s+штраф|free\s+cancel", re.I)
NO_REFUND = re.compile(r"невозвратн|без\s+(возможности\s+)?отмен|non-?refund", re.I)
SOLD_OUT = re.compile(r"нет\s+свободных|нет\s+мест|распродан|no\s+availability|sold\s+out|"
                      r"нет\s+доступных\s+(номеров|вариантов)", re.I)


@dataclass
class Found:
    price: int = None          # итог за весь срок, ₽
    confidence: str = "none"   # high: нашли номер и тариф с бесплатной отменой; medium: номер; low: только по странице
    note: str = ""
    snippet: str = ""          # кусок страницы, откуда взяли цену
    sold_out: bool = False
    hotel_ok: bool = None      # нейросеть: это страница того же отеля (None — не проверяли)


def _words(s):
    return {w for w in re.findall(r"[а-яёa-z]{3,}", (s or "").lower()) if w not in STOP}


def _match(room_words, line):
    if not room_words or len(line) > 140:
        return 0.0
    lw = _words(line)
    # «делюкс» ≈ «делюксе», «балконом» ≈ «балкон»: сравниваем по первым 5 буквам
    stems = {w[:5] for w in lw}
    hit = sum(1 for w in room_words if w[:5] in stems)
    return hit / len(room_words)


def _prices(line):
    return [money_value(m) for m in MONEY_RE.finditer(line)]


def booking_meal(b):
    try:
        return b["meal"]
    except (KeyError, IndexError):
        return None


def meal_note(m):
    return MEALS.get(m, "питание не указано")


def nights(b):
    try:
        return max(1, (date.fromisoformat(b["checkout"]) - date.fromisoformat(b["checkin"])).days)
    except Exception:
        return 1


def find_price(text, b):
    paid, n = b["paid_price"], nights(b)
    lines = [" ".join(l.split()) for l in (text or "").splitlines()]
    lines = [l for l in lines if l]

    def total(p):
        if 0.4 * paid <= p <= 1.6 * paid:
            return p
        if n > 1 and 0.4 * paid <= p * n <= 1.6 * paid:
            return p * n
        return None

    def tariff(i, lo, hi):
        """Условия отмены тарифа с ценой в строке i: сначала сама строка, потом ближайшие соседи."""
        for j in (i, i - 1, i + 1, i - 2, i + 2, i - 3):
            if lo <= j < hi:
                if NO_REFUND.search(lines[j]):
                    return "no"
                if FREE_CANCEL.search(lines[j]):
                    return "free"
        return "?"

    def meal_at(i, lo):
        """Питание тарифа с ценой в строке i: сама строка, потом строки выше без своих цен."""
        for j in (i, i - 1, i - 2):
            if j < lo or (j != i and _prices(lines[j])):
                break
            m = find_meal(lines[j])
            if m:
                return m
        return None

    want = booking_meal(b)

    def pick(idx_range, why):
        lo, hi = idx_range.start, idx_range.stop
        cands = []  # (price, условия, i, питание)
        for i in idx_range:
            for p in _prices(lines[i]):
                t = total(p)
                if t is not None:
                    cands.append((t, tariff(i, lo, hi), i, meal_at(i, lo)))
        if not cands:
            return None
        meal_ok = False
        if want:
            same = [c for c in cands if c[3] == want]
            if same:
                cands, meal_ok = same, True
            else:
                # питание у тарифа не подписано — может подойти, но уверенности нет
                cands = [c for c in cands if c[3] is None]
                if not cands:
                    return "meal"
        free = [c for c in cands if c[1] == "free"]
        best = min(free or [c for c in cands if c[1] != "no"] or cands)
        i = best[2]
        return best[0], bool(free), "\n".join(lines[max(0, i - 3): i + 2]), meal_ok

    rw = _words(b["room"])
    anchors = [i for i, l in enumerate(lines) if _match(rw, l) >= 0.67] if rw else []
    if anchors:
        # блок номера: от заголовка до следующего «похожего на заголовок номера» места, но не дальше 40 строк
        a = anchors[0]
        end = min(len(lines), a + 40)
        for j in range(a + 3, end):
            if re.match(r"^(номер|стандарт|комфорт|делюкс|люкс|полулюкс|апартамент|студи|семейн|улучшенн|"
                        r"standard|superior|deluxe|suite|junior)\b", lines[j], re.I) and _match(rw, lines[j]) < 0.67:
                end = j
                break
        block = range(a, end)
        r = pick(block, "room")
        if r == "meal":
            return Found(None, "none", f"у этого номера нет тарифов «{meal_note(want)}», как в брони")
        if r:
            price, free, snip, meal_ok = r
            note = "тот же номер" + (", тариф с бесплатной отменой" if free else ", тариф не уточнён")
            note += f", {meal_note(want)}" if meal_ok else ", питание не сверено"
            return Found(price, "high" if free and meal_ok else "medium", note, snip)
        if SOLD_OUT.search(" ".join(lines[a:end])):
            return Found(None, "medium", "этот номер распродан", "\n".join(lines[a:end][:6]), sold_out=True)

    if SOLD_OUT.search(text or "") and not any(_prices(l) for l in lines):
        return Found(None, "low", "на эти даты свободных номеров нет", "", sold_out=True)
    r = pick(range(len(lines)), "page")
    if r and r != "meal":
        price, free, snip, _ = r
        return Found(price, "low", "номер на странице не нашёл, это минимальная похожая цена", snip)
    return Found(None, "none", "цен на странице не нашёл")


def _num(v):
    try:
        return round(float(str(v).replace(" ", "").replace("\u00a0", "").replace(",", ".")))
    except (TypeError, ValueError):
        return None


def find_price_llm(text, b, screenshot=None, price_ys=None, site=""):
    """Нейросеть ищет цену того же варианта и сверяет условия: тот же отель, тариф с бесплатной
    отменой, то же питание. Сначала по тексту страницы; если цены там нет — по скриншоту.

    Ответу не верим на слово:
    - другой отель → Found(hotel_ok=False), цену не берём;
    - тариф без бесплатной отмены или с другим питанием → цену не берём (это другой вариант);
    - цена из текста должна быть на странице дословно.
    Уверенность high — только если всё сверено и сумма найдена в тексте страницы;
    по скриншоту — не выше medium (снижение подтверждает админ)."""
    lines = [" ".join(l.split()) for l in (text or "").splitlines() if l.strip()]
    n, want = nights(b), booking_meal(b)
    on_page = {v for l in lines for v in _prices(l)}

    r = llm.check_page("\n".join(lines), b, n, meal_note(want), site) if lines else None
    images = None
    if (not r or (_num(r.get("price")) is None and not r.get("sold_out"))) and screenshot \
            and r is not None and r.get("hotel_matches") is not False:
        images = llm._tiles(screenshot, price_ys)
        if images:
            r = llm.check_page("\n".join(lines), b, n, meal_note(want), site, images=images) or r
    if not r:
        return None
    if r.get("hotel_matches") is False:
        return Found(None, "none", "нейросеть: на странице другой отель", str(r.get("quote") or "")[:300],
                     hotel_ok=False)
    hotel_ok = True if r.get("hotel_matches") is True else None
    if r.get("sold_out") is True and not _num(r.get("price")) and r.get("room_found") is not False:
        return Found(None, "medium", "нейросеть: номера на эти даты нет в продаже", str(r.get("quote") or "")[:300],
                     sold_out=True, hotel_ok=hotel_ok)
    p = _num(r.get("price"))
    if not p:
        return None
    if r.get("free_cancel") is False and b["cancel_until"]:
        return Found(None, "none", "нейросеть: у найденного тарифа нет бесплатной отмены — это другой вариант",
                     hotel_ok=hotel_ok)
    meal = r.get("meal") if r.get("meal") in MEALS else None
    if want and meal and meal != want:
        return Found(None, "none", f"нейросеть: у найденного тарифа {meal_note(meal)}, а в брони {meal_note(want)}",
                     hotel_ok=hotel_ok)
    in_text = p in on_page
    if not in_text and not images:
        return None  # такой суммы на странице нет — выдумала
    total = p * n if r.get("per_night") and n > 1 else p
    paid = b["paid_price"]
    if not (0.4 * paid <= total <= 1.6 * paid):
        return None
    quote = str(r.get("quote") or "")[:300]
    snippet = next((l for l in lines if quote and quote[:40] in l), quote)
    how = "по скриншоту" if not in_text else "по тексту страницы"
    if r.get("room_found") is not True:
        return Found(total, "low", f"нейросеть ({how}): номер из брони не нашла, похожая цена", snippet, hotel_ok=hotel_ok)
    checked = ["тот же номер"]
    if r.get("free_cancel") is True:
        checked.append("бесплатная отмена")
    if want and meal == want:
        checked.append(meal_note(want))
    full = (r.get("free_cancel") is True or not b["cancel_until"]) and (not want or meal == want) and hotel_ok
    conf = "high" if full and in_text else "medium"
    return Found(total, conf, f"нейросеть ({how}) сверила: " + ", ".join(checked), snippet, hotel_ok=hotel_ok)


def _rate_room(r):
    try:
        room = r["rooms"][0]
        return (room.get("room_data_trans", {}).get("ru", {}).get("main_name") or room.get("room_name") or "").strip()
    except (KeyError, IndexError, TypeError):
        return ""


def find_price_ostrovok(responses, b):
    """Островок рисует номера таблицей — в тексте страницы названия, условия и цены
    оказываются в разных местах. Зато страница сама загружает все тарифы отеля JSON-ом
    (hotel/search/.../hp/search): название номера, питание, срок бесплатной отмены, итог в ₽.
    Возвращает Found или None, если такого ответа на странице не было."""
    found = [data for u, data in responses or [] if "/hp/search" in u and isinstance(data, dict) and "rates" in data]
    if not found:
        return None
    rates = [r for data in found for r in data["rates"] or []]
    if not rates:
        return Found(None, "high", "на эти даты свободных номеров нет", sold_out=True)
    paid = b["paid_price"]
    rw = _words(b["room"])
    names = {_rate_room(r) for r in rates} - {""}

    def score(name):
        # какая доля слов названия на сайте есть в брони (бронь часто длиннее:
        # «…(тип кровати может измениться) для 2 гостей»), при равенстве — наоборот
        nw = {w[:5] for w in _words(name)}
        bw = {w[:5] for w in rw}
        if not nw or not bw:
            return (0.0, 0.0)
        return (len(nw & bw) / len(nw), len(nw & bw) / len(bw))

    best = max(names, key=score, default=None)
    if best is None or score(best)[0] < 0.67:
        return Found(None, "none", f"номер «{b['room'] or '?'}» не нашёл среди: " + "; ".join(sorted(names))[:300])

    cands = []  # (цена, есть бесплатная отмена, до какого числа, питание)
    for r in rates:
        if _rate_room(r) != best:
            continue
        for pt in (r.get("payment_options") or {}).get("payment_types") or []:
            if pt.get("show_currency_code") != "RUB":
                continue
            try:
                price = round(float(pt["show_amount"]))
            except (KeyError, TypeError, ValueError):
                continue
            if 0.4 * paid <= price <= 1.6 * paid:
                until = ((r.get("cancellation_info") or {}).get("free_cancellation_before") or "")[:10]
                meals = (r.get("meal_data") or {}).get("meals") or [{}]
                cands.append((price, bool(until), until, meal_kind(meals[0].get("value"))))
            break
    if not cands:
        return Found(None, "none", f"«{best}»: цены тарифов далеко от оплаченной {paid} ₽ — проверьте вручную")
    want = booking_meal(b)
    if want:
        same = [c for c in cands if c[3] == want]
        if not same:
            have = ", ".join(sorted({meal_note(c[3]) for c in cands}))
            return Found(None, "none", f"«{best}»: нет тарифов «{meal_note(want)}», как в брони (есть: {have})")
        cands = same
    free = [c for c in cands if c[1]]
    price, _, until, meal = min(free or cands)
    snip = f"{best} · {meal_note(meal)} · " + (f"бесплатная отмена до {until}" if until else "без бесплатной отмены") + f" · {price} ₽"
    meal_txt = meal_note(meal) if want else f"{meal_note(meal)} (питание в брони не указано — сверьте)"
    if free:
        return Found(price, "high" if want else "medium",
                     f"тот же номер, {meal_txt}, бесплатная отмена до {until} ({len(cands)} тарифов)", snip)
    return Found(price, "medium", f"тот же номер, {meal_txt}, но тарифов с бесплатной отменой нет", snip)
