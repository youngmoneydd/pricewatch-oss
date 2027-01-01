"""Разбор пересланного подтверждения брони (обычный текст письма/сообщения).

Ничего не угадываем «насмерть»: что не нашли, бот спросит у человека.
"""
import html
import re
from datetime import date, timedelta

# Месяц по первым буквам: «дек», «дек.», «декабря», «Dec», «December»
MONTHS = {
    "янв": 1, "фев": 2, "мар": 3, "апр": 4, "мая": 5, "май": 5, "июн": 6,
    "июл": 7, "авг": 8, "сен": 9, "окт": 10, "ноя": 11, "дек": 12,
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}
PLATFORMS = {
    "островок командировки": "Островок Командировки", "ostrovok.ru/business": "Островок Командировки",
    "corpsupport@ostrovok": "Островок Командировки",
    "ostrovok": "Островок", "островок": "Островок",
    "otello": "Отелло", "отелло": "Отелло", "airbnb": "Airbnb", "agoda": "Agoda",
    "sutochno": "Суточно", "суточно": "Суточно",
    "travel.yandex": "Яндекс Путешествия", "яндекс путешеств": "Яндекс Путешествия",
    "sutochno": "Суточно", "суточно": "Суточно",
    "101hotels": "101Hotels", "tvil": "Твил", "твил": "Твил",
    "avito": "Авито", "booking.com": "Booking", "ozon": "Ozon Travel",
    "tutu": "Туту", "alean": "Алеан", "bronevik": "Броневик",
}

_month_re = r"(янв|фев|мар|апр|ма[яй]|июн|июл|авг|сен|окт|ноя|дек|jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[а-яa-z]*\.?"
DATE_NUM = re.compile(r"\b(\d{1,2})[./](\d{1,2})(?:[./](\d{2,4}))?\b")
DATE_TXT = re.compile(r"\b(\d{1,2})\s*" + _month_re + r"(?:\s*,?\s*(\d{4}))?", re.I)
# Английские письма: «Sep 2, 2026», «September 3, 2026» — месяц перед днём
DATE_EN = re.compile(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?\b"
                     r"(?!\s*:)(?:,?\s+(\d{4})\b)?", re.I)
URL_RE = re.compile(r"https?://[^\s<>\"')]+", re.I)
_NUM = r"(\d{1,3}(?:[   ,]\d{3})+|\d{1,7})(?:[.,]\d{1,2})?"
# «23 783,00 ₽», «18 900 руб.», а также валюта впереди: «RUB 23,783.00», «₽ 23 783»
_CUR_AFTER = r"(₽|руб\.?|р\.|rub\b|[РP]\b|zł|pln\b|aed\b|eur\b|€|usd\b|\$|gbp\b|£|azn\b|₼|try\b|₺|kzt\b|₸|"\
              r"gel\b|₾|thb\b|฿|cny\b|byn\b|amd\b|uzs\b|vnd\b|idr\b|lkr\b)"
_CUR_BEFORE = r"(₽|\brub\b|\bpln\b|\baed\b|\beur\b|€|\busd\b|\$|\bgbp\b|£|\bazn\b|₼|\btry\b|₺|\bkzt\b|₸|"\
               r"\bgel\b|₾|\bthb\b|฿)"
# «23 783,00 ₽», «279 zł», «AED 2,324.26», «€ 3,035.08». Группы: 1 сумма + 2 валюта | 3 валюта + 4 сумма
MONEY_RE = re.compile(_NUM + r"\s*" + _CUR_AFTER + r"|" + _CUR_BEFORE + r"\s*" + _NUM, re.I)
CURRENCY = {"₽": "RUB", "руб": "RUB", "р": "RUB", "rub": "RUB", "p": "RUB", "zł": "PLN", "pln": "PLN",
            "aed": "AED", "eur": "EUR", "€": "EUR", "usd": "USD", "$": "USD", "gbp": "GBP", "£": "GBP",
            "azn": "AZN", "₼": "AZN", "try": "TRY", "₺": "TRY", "kzt": "KZT", "₸": "KZT", "gel": "GEL",
            "₾": "GEL", "thb": "THB", "฿": "THB", "cny": "CNY", "byn": "BYN", "amd": "AMD", "uzs": "UZS",
            "vnd": "VND", "idr": "IDR", "lkr": "LKR"}


def money_currency(m):
    """Код валюты суммы, найденной MONEY_RE: RUB, EUR, AED…"""
    cur = (m.group(2) if m.group(1) else m.group(3)) or "₽"
    return CURRENCY.get(cur.lower().rstrip("."), "RUB")


def money_amount(m):
    """Сумма с копейками: «67.5 $» → 67.5, «23 783,00 ₽» → 23783.0, «2,324.26» → 2324.26."""
    num = m.group(1) or m.group(4)
    whole = int(re.sub(r"\D", "", num))
    rest = m.group(0)[m.group(0).find(num) + len(num):]
    frac = re.match(r"[.,](\d{1,2})(?!\d)", rest)
    return whole + (int(frac.group(1)) / (10 ** len(frac.group(1))) if frac else 0)


def money_value(m):
    return int(round(money_amount(m)))
PRICE_KEYS = re.compile(r"итог|всего|стоимост|сумм|к оплате|оплачено|цена|total|price|amount", re.I)
CANCEL_KEYS = re.compile(r"отмен|cancel", re.I)
FREE_RE = re.compile(r"бесплатн|free\b|без штраф|no fee|0[.,]00\s*(?:₽|руб)|"
                     r":\s*(?:[A-Z]{3}|[€$£₽])?\s*0(?:[.,]0{1,2})?\s*(?:[A-Z]{3}|[€$£₽]|руб\.?)?\s*$", re.I)
NONREF_RE = re.compile(r"non-?refundable|невозвратн|не возвращается|не подлежит возврату|"
                       r"без возможности (?:бесплатной )?отмены|no free cancellation|отмена невозможна", re.I)
CHECKIN_KEYS = re.compile(r"заезд|check-?in|прибыти|с\s", re.I)
CHECKOUT_KEYS = re.compile(r"выезд|check-?out|отъезд|по\s", re.I)

# Питание: от частного к общему — «завтрак, обед и ужин» это пансион, а не «завтрак»;
# отрицания («завтрак не включён») раньше всего
MEALS = {"nomeal": "без питания", "breakfast": "завтрак", "half-board": "полупансион",
         "full-board": "полный пансион", "all-inclusive": "всё включено"}
MEAL_RULES = [
    ("nomeal", r"без\s+питани|питание\s+не\b|завтрак\w*\s+предоставляется\s+по\s+цене|"
               r"завтрак\w*\s+за\s+(?:дополнительную\s+)?плату|breakfast\s+(?:is\s+)?available\s+for|"
               r"breakfast\s+costs|без\s+завтрак|завтрак\s+не\s+включ|"
               r"room\s+only|no\s+meals?|nomeal"),
    ("all-inclusive", r"вс[её]\s+включено|all[\s-]+inclusive|ультра"),
    ("full-board", r"полн\w*\s+пансион|завтрак\w*,?\s+обед\w*\s+и\s+ужин|тр[её]хразов|full[\s-]+board"),
    ("half-board", r"полупансион|завтрак\w*\s+(и|\+)\s+ужин|half[\s-]+board|breakfast\s+(?:and|&|\+)\s+dinner"),
    ("breakfast", r"завтрак|breakfast"),
]
MEAL_RULES = [(k, re.compile(p, re.I)) for k, p in MEAL_RULES]


def find_meal(text):
    """Тип питания в тексте: nomeal|breakfast|half-board|full-board|all-inclusive или None."""
    for key, rx in MEAL_RULES:
        if rx.search(text or ""):
            return key
    return None


def meal_kind(code):
    """Код питания с сайта (Островок: breakfast-buffet, half-board-dinner, ultra-all-inclusive…) → наш тип."""
    c = (code or "").lower()
    for key in ("nomeal", "all-inclusive", "full-board", "half-board", "breakfast"):
        if key in c:
            return key
    return None


def _month(word):
    return MONTHS.get(word.lower()[:3])


def _mk(d, m, y, today):
    if y is None:
        y = today.year
        try:
            if date(y, m, d) < today:
                y += 1
        except ValueError:
            return None
    elif y < 100:
        y += 2000
    try:
        return date(y, m, d)
    except ValueError:
        return None


# Типичная ошибка распознавания скриншотов: «3 янв» читается как «Зянв» (буква З)
_OCR_3 = re.compile(r"(?<![А-Яа-яЁёA-Za-z\d])З(?=\s*" + _month_re + ")")


def find_dates(text, today=None):
    """Все даты в тексте в порядке появления: [(pos, date)]."""
    today = today or date.today()
    text = _OCR_3.sub("3", text)
    out = []
    for m in DATE_NUM.finditer(text):
        d, mo, y = int(m.group(1)), int(m.group(2)), m.group(3)
        if mo > 12:
            continue
        # «До аэропорта: 23.2 км», «рейтинг 8.9» — это не даты: у даты без года месяц двузначный
        if not y and (len(m.group(2)) < 2 or re.match(r"\s*(км|km|м\b|m\b|%|₽|руб)", text[m.end():m.end() + 5], re.I)):
            continue
        dt = _mk(d, mo, int(y) if y else None, today)
        if dt:
            out.append((m.start(), dt))
    for m in DATE_TXT.finditer(text):
        mo = _month(m.group(2))
        dt = _mk(int(m.group(1)), mo, int(m.group(3)) if m.group(3) else None, today) if mo else None
        if dt:
            out.append((m.start(), dt))
    for m in DATE_EN.finditer(text):
        dt = _mk(int(m.group(2)), _month(m.group(1)), int(m.group(3)) if m.group(3) else None, today)
        if dt and all(abs(p - m.start()) > 3 for p, _ in out):
            out.append((m.start(), dt))
    return sorted(out)


def _column_dates(lines, cancel, today):
    """PDF Booking: заголовки «ЗАЕЗД ОТЪЕЗД» в одной строке, ниже числа «27 29» и месяцы «ОКТЯБРЬ ОКТЯБРЬ».
    Года нет — берём год даты отмены (она всегда раньше заезда), иначе ближайший будущий."""
    for i, l in enumerate(lines):
        if not re.search(r"заезд|check-?in", l, re.I) or not re.search(r"отъезд|выезд|check-?out", l, re.I):
            continue
        days = months = None
        for nxt in lines[i + 1:i + 8]:
            if days is None:
                m = re.match(r"\s*(\d{1,2})\s+(\d{1,2})\b", nxt)
                if m and not re.match(r"\s*\d{1,2}\s+\d{1,2}\s*[:.]", nxt):
                    days = int(m.group(1)), int(m.group(2))
                    continue
            m = re.match(r"\s*" + _month_re + r"\s+" + _month_re, nxt, re.I)
            if m and days:
                months = _month(m.group(1)), _month(m.group(2))
                break
        if not (days and months and all(months)):
            continue
        ref = date.fromisoformat(cancel) if cancel else today
        ci = _mk(days[0], months[0], None, ref)
        co = _mk(days[1], months[1], None, ci) if ci else None
        if ci and co and co > ci:
            return ci, co
    return None


def parse_money(s):
    m = MONEY_RE.search(s)
    if not m:
        digits = re.sub(r"[^\d]", "", s)
        return int(digits) if digits and 2 < len(digits) < 8 else None
    return money_value(m)


def _junk(line):
    """Обрывки распознавания со скриншотов: значки «i», «1», «‹)» и т.п."""
    return len(re.sub(r"[^А-Яа-яЁёA-Za-z\d]", "", line)) <= 2


def _lines(text):
    """Строки текста. Если строка — подпись без даты («Заезд с 16:00»), а дата стоит
    на следующей строке («28 дек 2026»), склеиваем их: «Заезд с 16:00 28 дек 2026».
    Обрывки-значки между подписью и датой (часто на скриншотах) пропускаем."""
    raw = [l.strip() for l in text.splitlines() if l.strip()]
    out, i = [], 0
    label = re.compile(r"заезд|выезд|check-?in|check-?out|прибыти|отъезд|отмен", re.I)
    lone_type = re.compile(r"^(?:отель|гостиница|хостел|апарт-?отель|гостевой дом|hotel)\s*$", re.I)
    value_label = re.compile(r"^(?:total(?: price)?(?: \(\w{3}\))?|итого|общая стоимость|оплачено|к оплате|"
                             r"meal plan|план питания|питание|тип питания|предоплата|оплата при заселении|оплата на месте|"
                             r"доплата при заселении|оплата отелю)\s*:?$", re.I)
    while i < len(raw):
        l = raw[i]
        if lone_type.match(l) and i + 1 < len(raw):
            out.append(l.strip() + " " + raw[i + 1])
            i += 2
            continue
        if value_label.match(l) and i + 1 < len(raw):
            out.append(l + " " + raw[i + 1])
            i += 2
            continue
        if label.search(l) and not find_dates(l):
            j = i + 1
            while j < len(raw) and j <= i + 2 and _junk(raw[j]):
                j += 1
            if j < len(raw) and find_dates(raw[j]) and not label.search(raw[j]):
                out.append(l + " " + raw[j])
                i = j + 1
                continue
        out.append(l)
        i += 1
    return out


ROOM_WORDS = re.compile(r"одномест|двухмест|трехмест|трёхмест|стандарт|делюкс|люкс|полулюкс|сюит|студи|апартамент|"
                        r"семейн|комфорт|супериор|standard|superior|deluxe|suite|studio|double|twin|king|queen|"
                        r"apartment|family|single|triple|room\b", re.I)


def _room(lines, hotel=None):
    """Название номера без подписи «Номер:»: строка со словом «номер» и типом номера
    («Двухместный номер Superior (тип …»). Продолжение на следующих строках приклеиваем."""
    for i, l in enumerate(lines):
        if hotel and hotel[:15].lower() in l.lower():
            continue  # «Crown Suites Hotel» — это отель, а не номер, хоть и со словом suite
        if re.search(r"@|https?://|www\.|\+?\d[\d\s()-]{8,}\d", l):
            continue  # почта, ссылка, телефон отеля
        if (not ROOM_WORDS.search(l) or re.match(r"номер\s+за\b", l, re.I) or MONEY_RE.search(l)
                or re.search(r"подтвержд|бронировани|заказ|hosted by|хозя", l, re.I)):
            continue
        if not re.search(r"номер|room|апартамент|apartment|студи|сюит|suite|studio", l, re.I):
            continue
        if "  " in l:
            # «Your reservation  2 nights, Deluxe Room» (таблица письма) или «Семейные апартаменты  Служба
            # поддержки» (колонки PDF) — берём ту часть, где тип номера
            l = next((p for p in l.split("  ") if ROOM_WORDS.search(p)), l)
        l = re.sub(r"^\d+\s+(?:nights?|ноч\w*|суток|сутки),\s*", "", l, flags=re.I)
        parts = [_cut_bleed(l)]
        for nxt in lines[i + 1:i + 4]:
            if _junk(nxt) or (find_dates(nxt) and len(re.sub(r"\W", "", _OCR_3.sub("3", nxt))) <= 9):
                continue  # обрывок значка или дата из соседней колонки («Зянв 2027»)
            nxt = re.sub(r"^(?:[^А-Яа-яЁёA-Za-z]{1,3}|[A-Za-z]{1,2})\s+", "", nxt)  # «oS кровати…» — мусор от картинки
            if nxt[:1].islower() and not MONEY_RE.search(nxt):
                parts.append(_cut_bleed(nxt) if not re.search(r"итого|стоимост", nxt, re.I)
                             else re.split(r"\s+(?:итого|стоимост)", nxt, flags=re.I)[0])
            else:
                break
        return re.sub(r"^[^А-Яа-яЁёA-Za-z]+", "", " ".join(parts))[:120]
    return None


# Адрес и город: отели с одинаковым названием бывают в разных городах
STREET_RE = re.compile(r"\b(ул|улица|просп|пр-т|наб|набережная|шоссе|пер|переулок|бульвар|б-р|пл|площадь|мкр|"
                       r"проезд|тупик|аллея|дорога|road|street|st|avenue|ave|blvd|boulevard|drive|lane|rd|"
                       r"cad|caddesi|sok|sokak|jalan|soi)\b\.?", re.I)
REGION_RE = re.compile(r"край|област|обл\.|район|р-н|республик|автономн|округ|province|region|governorate|"
                       r"emirate|эмират|county|state\b", re.I)
COUNTRIES = {"россия", "рф", "российская федерация", "russia", "оаэ", "uae", "united arab emirates",
             "объединенные арабские эмираты", "объединённые арабские эмираты", "турция", "turkey", "türkiye",
             "египет", "egypt", "таиланд", "тайланд", "thailand", "грузия", "georgia", "абхазия", "беларусь",
             "армения", "armenia", "казахстан", "kazakhstan", "узбекистан", "вьетнам", "vietnam", "индонезия",
             "indonesia", "шри-ланка", "sri lanka", "мальдивы", "maldives", "китай", "china", "италия", "italy",
             "испания", "spain", "франция", "france", "греция", "greece", "кипр", "cyprus", "черногория",
             "montenegro", "сербия", "serbia", "азербайджан", "azerbaijan", "катар", "qatar", "оман", "oman",
             "польша", "poland", "polska", "великобритания", "uk", "united kingdom", "англия", "england",
             "германия", "germany", "чехия", "czech republic", "czechia", "португалия", "portugal",
             "сша", "usa", "united states", "япония", "japan", "корея", "south korea", "индия", "india",
             "türkiye", "turkiye"}


def city_from_address(addr):
    """«Jumeirah Beach Road, Дубай» → «Дубай»; «Россия, Краснодарский край, г. Сочи, ул. Ленина, 1» → «Сочи»;
    «Jumeirah Beach Road, Умм Сукейм, Дубай, ОАЭ» → «Дубай» (адрес начинается с улицы — город ближе к концу)."""
    parts = (addr or "").split(",")
    if len(parts) >= 3 and parts[-1].strip().lower() in COUNTRIES and parts[0].strip().lower() not in COUNTRIES:
        parts = parts[:-1][::-1]  # страна в конце: город — ближайшая к ней часть («…, İstanbul, Турция», «…, Краков, 30-039, Польша»)
    elif parts and (STREET_RE.search(parts[0]) or re.search(r"\d", parts[0])):
        parts = parts[::-1]
    for part in parts:
        part = " ".join(w for w in part.split() if not re.search(r"\d", w)) or part  # «London N1 5PW» → London
        p = re.sub(r"^(г\.|г\s|город\s|пгт\.?\s|пос\.\s|посёлок\s|поселок\s|с\.\s)", "", part.strip(), flags=re.I)
        p = p.strip(" .")
        if (len(p) < 2 or re.search(r"\d", p) or STREET_RE.search(p) or REGION_RE.search(p)
                or p.lower() in COUNTRIES or not p[:1].isalpha() or len(p) > 40):
            continue
        return p
    return None


def city_from_url(url):
    """Город из ссылки на отель: ostrovok.ru/hotel/russia/sochi/…, travel.yandex.ru/hotels/sochi/…"""
    m = re.search(r"ostrovok\.ru/hotel/[^/]+/([^/]+)/", url or "") or \
        re.search(r"travel\.yandex\.ru/hotels/([^/?]+)/[^/?]+", url or "")
    return m.group(1).replace("_", " ").replace("-", " ").title() if m else None


HOTEL_WORDS = re.compile(r"\b(отель|гостиница|гостевой дом|хостел|апарт[-\s]?отель|апартаменты|санаторий|пансионат|"
                         r"база отдыха|вилла|мини-отель|мини-гостиница|hotel|resort|inn|hostel|apartments?|"
                         r"villa|suites|spa|lodge|guest\s?house)\b", re.I)
NOT_TITLE = re.compile(r"предоплат|внесли|здравствуйте|детали|правила|служба|поддержк|расположение|"
                       r"confirmed|thanks|спасибо|you’re all set|you're all set|hosted by|expecting you|"
                       r"subject:|from:|бронировани|заказ|подтвержд|№|хозяин|хост\b|host\b|командированн|гост(ь|я|ей|и)\b|"
                       r"заезд|выезд|прибытие|отъезд|на карте|отзыв|отлично|хорошо|превосходно|потрясающе|великолепно|показать|понравил|"
                       r"нейросет|где выспаться|с видом на|скидк|бонус|войти|найти|рядом|>|»|«", re.I)
RATING_TAIL = re.compile(r"\s+(отлично|хорошо|очень хорошо|превосходно|потрясающе|великолепно|"
                         r"top|топ|\d[.,]\d)\b.*$", re.I)


def _title_like(l):
    l = l.strip()
    return (3 <= len(l) <= 70 and l[:1].isupper() and not NOT_TITLE.search(l)
            and not MONEY_RE.search(l) and not find_dates(l) and l.count(",") == 0
            and len(re.findall(r"[А-Яа-яЁёA-Za-z]", l)) >= 3)


# Склейка колонок на скриншотах: справа от названия/номера оказываются дата, кнопки и ссылки
COLUMN_BLEED = re.compile(r"\s+(применить промокод|детали тарифа|важная информация|детали\b|стоимость\b|"
                          r"итого\b|заезд\b|выезд\b|показать на карте|служба поддержки|support\b|"
                          r"не включено в стоимость|not included|оплачивается на месте|to be paid|"
                          r"городской налог|city tax|\d{1,2}/7\b)", re.I)


def _cut_bleed(l):
    m = COLUMN_BLEED.search(l)
    if m:
        l = l[:m.start()]
    ds = [p for p, _ in find_dates(l)]
    if ds and ds[0] > 5:
        l = l[:ds[0]]
    return l.strip(" ,;:—–-*")


def _clean_title(l):
    l = RATING_TAIL.sub("", _cut_bleed(l.strip()))
    words = l.split()
    while words and len(re.sub(r"[^А-Яа-яЁёA-Za-z\d]", "", words[-1])) <= 2 and not words[-1].isdigit():
        words.pop()  # обрывки значков в конце: «Ga», «[2]»
    return " ".join(words)[:120]


def _is_address(l):
    l = l.strip()
    return ("," in l and (STREET_RE.search(l) or re.search(r"\d", l)
                          or any(c in l.lower() for c in COUNTRIES))) and not MONEY_RE.search(l)


def _title_before_host(lines):
    for i, l in enumerate(lines[1:], 1):
        if re.search(r"hosted by|хозяин|хозяйка", l, re.I) and _title_like(lines[i - 1]):
            return _clean_title(lines[i - 1])
    return None


def _title(lines):
    """Название отеля со страницы или скриншота: заголовок со словом «Отель/Hotel»,
    а если такого нет — строка-заголовок прямо над адресом («Чеботарёвъ» / «Сочи, Виноградная ул., 12»)."""
    # «Бронирование подтверждено: Апартаменты с видом на море» — название после двоеточия
    for l in lines:
        m = re.match(r".*подтвержден\w*\s*[:—–-]\s*(.{3,70})$", l, re.I)
        if m and not re.search(r"№|\d{5,}", m.group(1)) and not re.search(r"номер\s+подтвержд|confirmation", l, re.I) \
                and len(re.findall(r"[^\W\d_]", m.group(1))) >= 3:
            return _clean_title(m.group(1))
    addr_idx = [i for i, l in enumerate(lines) if _is_address(l)]
    best = None
    for i, raw in enumerate(lines):
        l = _clean_title(raw)                      # сначала срезаем «Отлично 8,2» и обрывки значков
        if not (HOTEL_WORDS.search(l) and _title_like(l)):
            continue
        near = any(0 < a - i <= 3 for a in addr_idx)
        score = (2 if near else 0) + (1 if re.match(r"(отель|гостиница|hotel)\b", l, re.I) else 0)
        if best is None or score > best[0]:
            best = (score, l)
    if best:
        return best[1]
    for a in addr_idx:
        for l in reversed(lines[max(0, a - 2):a]):
            if _title_like(l):
                return _clean_title(l)
    return None


def _address(lines, hotel):
    """Адрес: строка «Адрес: …» или строка сразу под названием отеля («Jumeirah Beach Road, Дубай»)."""
    for i, l in enumerate(lines):
        m = re.match(r"(?:адрес|address|местоположение|расположение|location)\s*(?:отеля|объекта)?\s*[:\-—]?\s*(.{4,})", l, re.I)
        if m and "," in m.group(1):
            return _clean_address(m.group(1))
        if re.fullmatch(r"(?:адрес|address|location|местоположение)\s*:?", l.strip(), re.I) and i + 1 < len(lines):
            return _clean_address(lines[i + 1])
    if not hotel:
        return None
    # строка-заголовок с названием, а не тема письма («Ваше бронирование в Wine Apartments подтверждено»)
    idx = next((i for i, l in enumerate(lines) if l.lower().startswith(hotel[:20].lower()) and len(l) < len(hotel) + 20),
               None)
    if idx is None:
        idx = next((i for i, l in enumerate(lines) if hotel[:20].lower() in l.lower()), None)
    if idx is None:
        return None
    for l in lines[idx + 1:idx + 4]:
        if _junk(l):
            continue
        if MONEY_RE.search(l) or find_dates(l) or ROOM_WORDS.search(l):
            break
        # строка с улицей или номером дома; поле поиска «Сочи, Россия» адресом не считаем
        country_last = l.split(",")[-1].strip().lower() in COUNTRIES
        if ("," in l or STREET_RE.search(l)) and (STREET_RE.search(l) or re.search(r"\d", l) or country_last) \
                and len(l) <= 160:
            return _clean_address(l)
    # на страницах адрес бывает далеко под названием (за рейтингом, кнопками) — ищем строку с улицей
    for l in lines:
        if _is_address(l) and STREET_RE.search(l) and len(l) <= 200:
            return _clean_address(l)
    return None


def _clean_address(l):
    l = re.sub(r"^[©@®QqОо9]\s+(?=\S{3,})", "", l.strip())          # значок метки на карте
    l = re.split(r"\s+[—–-]\s+|\s+показать на карте|\s+•\s+", l, flags=re.I)[0]
    return l.strip(" .,")[:150]


def clean_email(text):
    """Пересланное письмо: «> » в начале строк, ссылки в <…>, служебные символы — убираем,
    чтобы остались строки вида «Общая стоимость  279 zł». Табуляция (таблицы писем) — в два пробела."""
    text = html.unescape(text or "").replace("\u0138", "к")  # PDF Booking: «ĸ» вместо «к» («оĸтября»)
    if text.lstrip().startswith('{"@context"'):
        # 101Hotels: перед письмом — служебный JSON с разорванными строками; письмо — с первой русской фразы
        m = re.search(r"^.*[А-Яа-яЁё]{4,}.*$", text, re.M)
        text = text[m.start():] if m else text
    text = re.sub(r"\[\]\([^)]*\)", " ", text)                     # [](ссылка) — картинки и кнопки
    text = re.sub(r"\[([^\]]+)\]\((?:https?://|mailto:|tel:)[^)]*\)", r"\1", text)
    out = []
    for l in text.splitlines():
        l = re.sub(r"^\s*(?:>\s?)+", "", l).replace("\ufffc", " ").replace("\t", "  ")
        if l.strip().startswith("|") or l.count(" | ") >= 1:
            if re.fullmatch(r"[\s|:-]*", l):
                continue  # разделители таблицы
            l = "  ".join(c.strip() for c in l.strip().strip("|").split("|") if c.strip())
        l = re.sub(r"<(?:https?://|mailto:|tel:)[^>]*>", " ", l)
        l = re.sub(r"https?://\S+", " ", l).strip()
        if l:
            out.append(re.sub(r"[ \u00a0]{3,}", "  ", l))
    return "\n".join(out)


def parse_booking(text, today=None):
    today = today or date.today()
    res = {"raw_text": text[:4000]}
    raw = text
    text = clean_email(text)
    low = raw.lower().replace("\u0138", "к")

    for key, name in PLATFORMS.items():
        # слово целиком: «круглосуточно» — не Суточно
        if re.search(r"(?<![а-яёa-z])" + re.escape(key), low):
            res["platform"] = name
            break

    # бронь на сайте самого отеля: «Забронировано на официальном сайте Курорт Заокские Поля»
    m = re.search(r"(?:забронировано|бронирование)\s+на\s+официальном\s+сайте\s+([^\n]{3,80})", text, re.I)
    if m:
        res["platform"] = "Сайт отеля"
        res["direct_hotel"] = _clean_title(m.group(1).strip(" .,"))

    urls = URL_RE.findall(raw)
    if urls:
        # ссылка на страницу отеля важнее, чем ссылка на ЛК/письмо
        hotelish = [u for u in urls if re.search(r"/hotel/|/hotels/|otel|object|/rooms/|/h/", u, re.I)
                    and not re.search(r"directions|mybooking|confirmation|secure\.|/users/", u, re.I)]
        url = (hotelish or urls)[0].rstrip(".,;").replace("&amp;", "&")
        if hotelish and re.search(r"booking\.com|airbnb\.|ostrovok\.ru", url):
            url = url.split("?")[0]  # метки рассылки не нужны, даты бот подставит сам
        res["url"] = url

    lines = _lines(text)

    # Цена: строка с ключевым словом, иначе максимальная сумма в тексте
    priced = []
    for l in lines:
        for m in MONEY_RE.finditer(l):
            priced.append((PRICE_KEYS.search(l) is not None and not re.search(r"ндс|vat|налог|tax|за ноч|night", l, re.I),
                           money_value(m), money_currency(m)))
    keyed = [(p, c) for k, p, c in priced if k and p]
    pool = keyed or [(p, c) for _, p, c in priced if p]
    if pool:
        # основная валюта брони — та, в которой больше сумм (рубли при оплате, злотые у польского отеля…)
        cur = max({c for _, c in pool}, key=lambda c: sum(1 for _, x in pool if x == c))
        res["price"] = max(p for p, c in pool if c == cur)
        if cur != "RUB":
            res["currency"] = cur

    # Предоплата + оплата при заселении (Суточно и др.) — полная цена брони, если отдельного «Итого» нет
    pre = [(l, MONEY_RE.search(l)) for l in lines if re.match(r"предоплата\b", l, re.I) and MONEY_RE.search(l)]
    rest = [(l, MONEY_RE.search(l)) for l in lines
            if re.match(r"(?:оплата при заселении|оплата на месте|доплата при заселении)\b", l, re.I) and MONEY_RE.search(l)]
    if pre and rest and not any(re.match(r"(?:итого|всего|общая стоимость)", l, re.I) for l in lines):
        total = money_amount(pre[0][1]) + money_amount(rest[0][1])
        res["price"] = int(round(total))
        cur = money_currency(pre[0][1])
        if cur != "RUB":
            res["currency"] = cur
        else:
            res.pop("currency", None)

    # Отмена. На скриншотах дата бывает на пару строк ниже подписи, а между ними — текст
    # из соседней колонки: «Бесплатная отмена … Оплата сейчас» / «включено i» / «До 3 декабря*»
    for i, l in enumerate(lines):
        if CANCEL_KEYS.search(l) and (FREE_RE.search(l) or not NONREF_RE.search(l)):
            ds = find_dates(l, today)
            if ds and MONEY_RE.search(l) and not FREE_RE.search(l):
                continue  # «Стоимость отмены до 14 мая: 279 zł» — штраф, а не бесплатная отмена
            if not ds:
                label_free = FREE_RE.search(l)
                for nxt in lines[i + 1:i + 4]:
                    m = re.match(r"\s*(?:до|before|until|till)\s+(.{3,60})", nxt, re.I)
                    # «до 14 мая 23:59: 279 zł» — это штраф, а не бесплатная отмена
                    if m and find_dates(m.group(1), today) and (label_free or FREE_RE.search(nxt)):
                        l, ds = nxt, find_dates(m.group(1), today)
                        break
            if ds:
                until = ds[-1][1] if len(ds) > 1 and CANCEL_KEYS.search(l) else ds[0][1]
                # «До 3 сентября 00:00: бесплатно» — последний бесплатный день 2 сентября
                if re.search(r"(?:до|before|until)\s+[^:]{3,40}?\b(?:00:00|12:00\s*AM)\b", l, re.I):
                    until -= timedelta(days=1)
                res["cancel_until"] = until.isoformat()
                break

    # Заезд / выезд: сначала по ключевым словам, потом первые две будущие даты
    ci, co = _column_dates(lines, res.get("cancel_until"), today) or (None, None)
    for l in lines:
        if CANCEL_KEYS.search(l):
            continue
        ds = find_dates(l, today)
        if not ds:
            continue
        if len(ds) >= 2 and not ci:
            ci, co = ds[0][1], ds[1][1]
        elif re.search(r"заезд|check-?in|прибыт", l, re.I) and not ci:
            ci = ds[0][1]
        elif re.search(r"выезд|check-?out|отъезд", l, re.I) and not co:
            co = ds[0][1]
    if not (ci and co):
        cancel = res.get("cancel_until")
        ds = [d for _, d in find_dates(text, today) if d.isoformat() != cancel]
        ds = sorted(set(ds))
        if len(ds) >= 2:
            ci = ci or ds[0]
            co = co or next((d for d in ds if d > ci), None)
    if ci and co and co > ci:
        res["checkin"], res["checkout"] = ci.isoformat(), co.isoformat()
    elif ci and co:
        res["dates_reversed"] = [ci.isoformat(), co.isoformat()]  # бот скажет, что выезд раньше заезда

    if "cancel_until" not in res and res.get("checkin"):
        m = re.search(r"бесплатн\w*\s+отмен\w*\s+(?:не позднее,?\s+чем\s+)?за\s+(\d+)\s*(сут|дн|дней|час|ч\b)", text, re.I) or \
            re.search(r"free cancell?ation\s+(?:up to|until)\s+(\d+)\s*(day|hour)s?\s+before", text, re.I)
        if m:
            n = int(m.group(1))
            days = -(-n // 24) if m.group(2).lower().startswith(("час", "ч", "hour")) else n
            res["cancel_until"] = (date.fromisoformat(res["checkin"]) - timedelta(days=days)).isoformat()
    if "cancel_until" not in res and NONREF_RE.search(text):
        res["non_refundable"] = True
    elif "cancel_until" not in res and re.search(r"бесплатн\w*\s+отмен|отмена\s+бесплатн|free\s+cancell?ation", text, re.I):
        res["free_cancel_no_date"] = True   # бесплатная, но до какого числа — не сказано: спросим

    # Отель и номер — по ключевым словам
    for l in lines:
        m = re.match(r"(?:отель|гостиница|объект|hotel)\s*[:\-—]\s*(.+)", l, re.I)
        if m and "hotel" not in res:
            res["hotel"] = m.group(1)[:120]
        m = re.match(r"(?:номер|категория( номера)?|тип номера|room)\s*(?:[:\-—]|\s{2})\s*(.+)", l, re.I)
        if m and "room" not in res:
            res["room"] = m.group(2)[:120]
        m = re.search(r"(\d+)\s*(?:взросл|гост|чел|adults?\b|guests?\b)", l, re.I) or \
            re.search(r"(?:гост\w*|взросл\w*|guests?)\s*(?::|\s{2})\s*(\d+)\b", l, re.I)
        if m and "guests" not in res and not re.search(r"максимум|не более|maximum|max\b", l, re.I):
            res["guests"] = int(m.group(1))
    # Питание: сначала строка «Питание: …», потом любое упоминание
    keyed = [find_meal(l) for l in lines if re.search(r"питани|meal|board", l, re.I)]
    meal = next((k for k in keyed if k), None) or find_meal(text)
    if meal:
        res["meal"] = meal

    # Суточно: «Бронь №… | Объект №…», затем адрес и тип жилья (на одной строке или на следующих)
    if "hotel" not in res:
        types = r"(шале|апартаменты?|квартира|студия|дом|коттедж|комната|таунхаус|гостевой дом|мини-гостиница|" \
                r"гостиница|хостел|база отдыха|глэмпинг|вилла|\d-?\s?комнатная квартира)"
        for i, l in enumerate(lines):
            m = re.search(r"объект\s*№\s*\d+\s*(.*)$", l, re.I)
            if not m:
                continue
            tail = m.group(1).strip()
            mm = re.match(r"(.+?\d[\w/]*)\s+" + types + r"\s*$", tail, re.I)
            if mm:
                res["hotel"], res["address"] = mm.group(2).capitalize(), _clean_address(mm.group(1))
            elif i + 2 < len(lines) and re.fullmatch(types, lines[i + 2].strip(), re.I) and "," in lines[i + 1]:
                res["hotel"], res["address"] = lines[i + 2].strip().capitalize(), _clean_address(lines[i + 1])
            break
    if "hotel" not in res:
        # «Гостиница «Азимут»» — название в кавычках; иначе заголовок страницы/скриншота
        m = re.search(r"((?:отель|гостиница|гостевой дом|апарт[-\s]?отель|санаторий|база отдыха)\s+[«\"][^\n«»\"]{2,60}[»\"])", text, re.I)
        title = _title_before_host(lines) or _title(lines)
        if m:
            res["hotel"] = m.group(1).strip()
        elif title:
            res["hotel"] = title
        else:
            m = next((m for m in re.finditer(r"((?:Отель|Гостиница|Гостевой дом|Апарт[-\s]?отель|Санаторий|"
                                             r"База отдыха)\s+[^\n«»\"]{2,60})", text)
                      if not NOT_TITLE.search(m.group(1))), None)
            if m:
                res["hotel"] = _clean_title(m.group(1))

    if res.get("direct_hotel"):
        # название с «официального сайта» точнее заголовков: «Курорт Заокские Поля», а не «Фермерский дом»
        if res.get("hotel") and res["hotel"] != res["direct_hotel"] and "room" not in res and len(res["hotel"]) < 60:
            res["room"] = res["hotel"]
        res["hotel"] = res["direct_hotel"]
    res.pop("direct_hotel", None)

    # жильё посуточно: «2-комнатная квартира, Сочи, Депутатская улица, 9» — объект и адрес в одной строке
    if "hotel" not in res:
        for l in lines:
            m = re.match(r"((?:\d-?\s?комнатн\w+\s+)?(?:квартира|студия|апартаменты|дом|коттедж|комната|"
                         r"таунхаус|гостевой дом)[^,]{0,40}),\s*(.+)", l, re.I)
            if m and _is_address(m.group(2) + ","):
                res["hotel"], res["address"] = m.group(1).strip(), _clean_address(m.group(2))
                break
    # «№1: Фермерский дом  45 840 RUB» — номер/коттедж в строке стоимости
    if "room" not in res:
        for l in lines:
            m = re.match(r"\s*№\s*\d+\s*[:.]\s*([^\d|]{3,60}?)(?:\s{2,}|\s*$)", l)
            if m:
                res["room"] = m.group(1).strip()
                break
    # номер — после отеля: строка с названием отеля номером не считается
    if "room" not in res:
        room = _room(lines, res.get("hotel"))
        if room:
            res["room"] = room
    addr = res.get("address") or _address(lines, res.get("hotel"))
    if addr:
        res["address"] = addr
    city = None
    for l in lines:
        m = re.match(r"(?:город|city)\s*[:\-—]\s*(.+)", l, re.I)
        if m:
            city = m.group(1).strip()[:60]
            break
    city = city or city_from_address(addr) or city_from_url(res.get("url"))
    if city:
        res["city"] = city
    return res


REQUIRED = ("hotel", "checkin", "checkout", "price", "cancel_until")


def suspicious(d, today=None):
    """Поля, которые разобраны, но выглядят неправдоподобно: их стоит перепроверить нейросетью."""
    today = today or date.today()
    bad = set()
    h = d.get("hotel") or ""
    if h and len(re.findall(r"[^\W\d_]", h)) < 3:
        bad.add("hotel")                       # «6724.943.986» — номер брони, а не отель
    try:
        ci, co = date.fromisoformat(d["checkin"]), date.fromisoformat(d["checkout"])
        if (co - ci).days > 45 or ci > today + timedelta(days=550):
            bad |= {"checkin", "checkout"}
        if d.get("cancel_until") and date.fromisoformat(d["cancel_until"]) > ci:
            bad.add("cancel_until")
    except (KeyError, TypeError, ValueError):
        pass
    if d.get("price") is not None and d["price"] <= 0:
        bad.add("price")
    return bad


def looks_like_booking(d):
    """Есть ли в тексте хоть что-то от брони — иначе это просто сообщение («Привет»)."""
    return any(d.get(k) for k in ("hotel", "checkin", "checkout", "price", "cancel_until", "url", "dates_reversed"))


def score_text(text):
    """Насколько хорошо из текста разбирается бронь — для выбора лучшего варианта распознавания.
    Обязательные поля важнее, короткое чистое название отеля лучше склеенного с соседней колонкой."""
    d = parse_booking(text)
    sc = 3 * sum(1 for k in REQUIRED if d.get(k)) + sum(1 for k in ("room", "meal", "guests", "address") if d.get(k))
    if d.get("hotel") and not find_dates(d["hotel"]) and len(d["hotel"]) <= 60:
        sc += 1
    return sc
LABELS = {
    "hotel": "отель", "room": "номер", "checkin": "заезд", "checkout": "выезд",
    "price": "цена", "cancel_until": "бесплатная отмена до", "url": "ссылка",
    "platform": "площадка", "guests": "гостей", "meal": "питание", "address": "адрес",
}


def missing(d):
    miss = [k for k in REQUIRED if not d.get(k) and not (k == "cancel_until" and d.get("non_refundable"))]
    # без ссылки отель ищут по названию, а одноимённые отели бывают в разных городах
    if not d.get("url") and not (d.get("address") or d.get("city")):
        miss.append("address")
    return miss


# Исправления вида «цена 24500», «даты 30.12-03.01», «отмена 25.12», «ссылка https://..»
EDIT_RE = re.compile(r"^\s*(отель|номер|цена|даты|заезд|выезд|отмена|ссылка|площадка|гост[еи]й?|питание|адрес|город)\s*[:\-—]?\s*(.+)$", re.I | re.S)


def apply_edit(d, text, today=None):
    today = today or date.today()
    m = EDIT_RE.match(text)
    if not m:
        return False, None
    key, val = m.group(1).lower(), m.group(2).strip()
    if key == "отель":
        d["hotel"] = val[:120]
    elif key == "номер":
        d["room"] = val[:120]
    elif key == "площадка":
        d["platform"] = val[:60]
    elif key == "адрес":
        d["address"] = val[:150]
        d["city"] = city_from_address(val) or d.get("city")
    elif key == "город":
        d["city"] = val[:60]
    elif key == "питание":
        # «питание без» / «питание нет» тоже значит без питания
        meal = find_meal(val) or ("nomeal" if re.match(r"(без|нет|не\s)", val, re.I) else None)
        if not meal:
            return True, "Не понял питание. Пример: питание завтрак / без питания / полупансион / всё включено"
        d["meal"] = meal
    elif key.startswith("гост"):
        n = re.search(r"\d+", val)
        if not n:
            return True, "Не понял число гостей"
        d["guests"] = int(n.group())
    elif key == "цена":
        m = MONEY_RE.search(val)
        p = money_value(m) if m else parse_money(val + " ₽")
        if not p:
            return True, "Не понял сумму. Пример: цена 24 500"
        d["price"] = p
        if m:
            cur = money_currency(m)
            if cur == "RUB":
                d.pop("currency", None)
            else:
                d["currency"] = cur
    elif key == "ссылка":
        u = URL_RE.search(val)
        if not u:
            return True, "Нужна ссылка, начинающаяся с http"
        d["url"] = u.group(0)
    elif key == "отмена":
        ds = find_dates(val, today)
        if not ds:
            return True, "Не понял дату. Пример: отмена 25.12.2026"
        d["cancel_until"] = ds[0][1].isoformat()
        d.pop("non_refundable", None)
    elif key in ("заезд", "выезд"):
        d.pop("dates_reversed", None)
        ds = find_dates(val, today)
        if not ds:
            return True, "Не понял дату. Пример: заезд 30.12.2026"
        d["checkin" if key == "заезд" else "checkout"] = ds[0][1].isoformat()
    elif key == "даты":
        d.pop("dates_reversed", None)
        ds = find_dates(val, today)
        if len(ds) < 2:
            return True, "Нужны две даты. Пример: даты 30.12.2026 - 03.01.2027"
        d["checkin"], d["checkout"] = ds[0][1].isoformat(), ds[1][1].isoformat()
    return True, None
