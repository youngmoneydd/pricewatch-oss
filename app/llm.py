"""Нейросеть (Qwen) в помощь обычному разбору — включается ключом LLM_API_KEY в .env.

Где помогает:
1. Скриншот брони: модель с распознаванием картинок читает его сразу, без tesseract.
2. Письмо или PDF, где обычный разбор чего-то не нашёл, — модель дозаполняет пропуски.
3. Автопроверка: если на странице отеля цену того же номера не нашли правилами,
   модель читает текст страницы. Ответ принимаем, только если такая сумма на странице
   действительно есть, и всё равно отдаём админу на подтверждение.

Ходит в любой OpenAI-совместимый API (по умолчанию OpenRouter). Без ключа модуль молчит,
бот работает как раньше. Любая ошибка модели — не ошибка бота: просто работаем без неё.

Перед отправкой из текста вырезаются почта, телефоны, номера карт и броней, имена гостей.
Картинку так не почистить — она уходит провайдеру как есть.
"""
import base64
import io
import json
import logging
import re
import threading
import urllib.error
import urllib.request
from datetime import date

from . import config
from .parser import CURRENCY, MEALS

log = logging.getLogger("llm")
_lock = threading.Semaphore(2)  # не больше двух запросов к модели одновременно

MAX_TEXT = 12000      # символов письма/страницы в запросе — хватает с запасом и не дорого
MAX_IMAGE_SIDE = 1600  # пикселей по длинной стороне: читаемо и немного токенов


def enabled():
    return bool(config.LLM_API_KEY)


# ---------- персональные данные

_REDACT = [
    (re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), "[почта]"),
    (re.compile(r"(?<!\d)(?:\d{4}[ -]?){3}\d{4}(?!\d)"), "[карта]"),
    (re.compile(r"(?:\*{2,}|x{2,}|•{2,})\s?\d{4}", re.I), "[карта]"),
    # телефоны: +7 (999) 123-45-67, 8 999 123 45 67, +44 20 7946 0958. Даты и цены с точками не трогаем
    (re.compile(r"(?<!\w)(?<!\d[.,])(?:\+\d{1,3}|8)[\s(-]*\d{3}[\s)-]*\d{3}[\s-]*\d{2}[\s-]*\d{2}(?!\d|[.,]\d)"), "[телефон]"),
    (re.compile(r"(?<!\w)\+\d[\d\s()-]{8,}\d(?!\d|[.,]\d)"), "[телефон]"),
    # номер брони, PIN, код подтверждения — значение после ярлыка, если в нём есть цифры
    (re.compile(r"((?:номер|№|код|pin|пин|confirmation|reservation|booking|itinerary)\s*(?:заказа|брони|"
                r"бронирования|подтверждения|number|no\.?|code|id)?\s*[:№#]?\s*)(?=[A-Z.-]*\d)[A-Z0-9][A-Z0-9.-]{3,}",
                re.I), r"\1[номер]"),
    # имя гостя — значение после ярлыка, если это слова, а не «2 взрослых»
    (re.compile(r"((?:гость|фио|имя|guest name|lead guest|full name|на имя|заказчик|проживающ\w*|"
                r"booked by|забронировал\w*)\s*[:\-—]?\s*)[A-ZА-ЯЁ][^\n,;\d]{1,60}", re.I), r"\1[имя]"),
    (re.compile(r"\b((?i:здравствуйте|уважаем\w*|dear|hello|hi)\s*,?\s+)[A-ZА-ЯЁ][\w-]+(?:\s+[A-ZА-ЯЁ][\w-]+)?"),
     r"\1[имя]"),
]


def redact(text):
    for rx, repl in _REDACT:
        text = rx.sub(repl, text)
    return text


# ---------- запрос к модели

def _opener():
    if config.LLM_PROXY:
        from .telegram import socks5_opener
        return socks5_opener(config.LLM_PROXY).open
    return urllib.request.urlopen


def _chat(content, max_tokens=600, timeout=60):
    """Один запрос к модели, ответ — разобранный JSON-объект или None."""
    body = {
        "model": config.LLM_MODEL,
        "messages": [
            {"role": "system", "content": "Ты аккуратно извлекаешь данные. Отвечаешь только JSON-объектом, "
                                          "без пояснений. Не выдумываешь: чего нет в документе — null."},
            {"role": "user", "content": content},
        ],
        "temperature": 0,
        "max_tokens": max_tokens,
        "response_format": {"type": "json_object"},
    }
    req = urllib.request.Request(
        config.LLM_API_URL.rstrip("/") + "/chat/completions",
        data=json.dumps(body, ensure_ascii=False).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {config.LLM_API_KEY}",
                 "X-Title": "Price Watch"})
    with _lock:
        try:
            with _opener()(req, timeout=timeout) as r:
                resp = json.loads(r.read())
        except urllib.error.HTTPError as e:
            log.warning("модель ответила %s: %s", e.code, e.read()[:300])
            return None
        except Exception as e:
            log.warning("модель недоступна: %s", e)
            return None
    try:
        text = resp["choices"][0]["message"]["content"] or ""
        usage = resp.get("usage") or {}
        log.info("модель %s: %s+%s токенов", config.LLM_MODEL, usage.get("prompt_tokens"),
                 usage.get("completion_tokens"))
    except (KeyError, IndexError, TypeError):
        log.warning("непонятный ответ модели: %s", str(resp)[:300])
        return None
    m = re.search(r"\{.*\}", text, re.S)  # на случай ```json ... ```
    try:
        out = json.loads(m.group(0)) if m else None
    except ValueError:
        out = None
    if not isinstance(out, dict):
        log.warning("модель вернула не JSON: %s", text[:300])
        return None
    return out


# ---------- бронь

BOOKING_PROMPT = """Это подтверждение бронирования отеля или квартиры (письмо, PDF или скриншот).
Сегодня {today}. Верни JSON с полями:
"is_booking": true/false — это вообще подтверждение брони жилья?
"hotel": название отеля, курорта или объекта целиком («Курорт Заокские Поля»), без слов «Отель», «Гостиница», если они не часть названия. Тип номера или коттеджа («Фермерский дом», «Стандарт») — это room, а не hotel
"room": тип номера/коттеджа/категория
"address": адрес объекта
"city": город
"checkin", "checkout": даты заезда и выезда, YYYY-MM-DD
"price": итоговая сумма за всё проживание (не за ночь, не предоплата), число без пробелов
"currency": код валюты ISO (RUB, EUR, USD, KZT…)
"cancel_until": последний день БЕСПЛАТНОЙ отмены, YYYY-MM-DD; если отмена бесплатна до 00:00 какого-то дня — предыдущий день. ТОЛЬКО если дата или срок («за 3 дня до заезда») написаны в документе; не придумывай и не бери день перед заездом сам
"cancel_quote": точные слова документа, где указан срок бесплатной отмены, или null
"free_cancel_no_date": true, если написано, что отмена бесплатная, но дата и срок не указаны
"non_refundable": true, если тариф невозвратный (бесплатной отмены нет)
"meal": одно из {meals} или null; если завтрак есть в составе брони или «включён в стоимость» — breakfast
"guests": число гостей
"platform": где забронировано (Booking, Островок, Яндекс Путешествия, Суточно, Airbnb…) — только если площадка названа в документе; на собственном сайте отеля — "Сайт отеля"; не понятно — null
Чего нет — null. Год не указан — ближайшая будущая дата."""


def _iso(v):
    try:
        return date.fromisoformat(str(v)[:10]).isoformat()
    except (TypeError, ValueError):
        return None


def _clean_booking(raw):
    """Ответ модели → поля в том же виде, что у parser.parse_booking. Мусор отбрасываем."""
    if not raw or raw.get("is_booking") is False:
        return {}
    d = {}
    for k, limit in (("hotel", 120), ("room", 120), ("address", 150), ("city", 60), ("platform", 60)):
        v = raw.get(k)
        if isinstance(v, str) and v.strip() and v.strip().lower() not in ("null", "none", "-"):
            d[k] = " ".join(v.split())[:limit]
    for k in ("checkin", "checkout", "cancel_until"):
        if _iso(raw.get(k)):
            d[k] = _iso(raw[k])
    # срок отмены без цитаты с числом — выдумка («Бесплатная отмена бронирования» даты не содержит)
    if d.get("cancel_until") and not re.search(r"\d", str(raw.get("cancel_quote") or "")):
        d.pop("cancel_until")
    if raw.get("free_cancel_no_date") is True and not d.get("cancel_until"):
        d["free_cancel_no_date"] = True
    if d.get("checkin") and d.get("checkout") and d["checkout"] <= d["checkin"]:
        d.pop("checkin"), d.pop("checkout")
    try:
        price = round(float(str(raw.get("price")).replace(" ", "").replace(",", ".")))
        if price > 0:
            d["price"] = price
    except (TypeError, ValueError):
        pass
    cur = str(raw.get("currency") or "").upper().strip()
    if cur in set(CURRENCY.values()) and cur != "RUB":
        d["currency"] = cur
    if raw.get("non_refundable") is True and not d.get("cancel_until"):
        d["non_refundable"] = True
    if raw.get("meal") in MEALS:
        d["meal"] = raw["meal"]
    try:
        g = int(raw.get("guests"))
        if 0 < g < 30:
            d["guests"] = g
    except (TypeError, ValueError):
        pass
    return d


def _prompt(today=None):
    return BOOKING_PROMPT.format(today=(today or date.today()).isoformat(), meals=", ".join(MEALS))


def read_booking_text(text, today=None):
    """Текст письма/PDF → поля брони (dict, может быть пустым)."""
    if not enabled() or not text:
        return {}
    content = _prompt(today) + "\n\nДокумент:\n" + redact(text)[:MAX_TEXT]
    return _clean_booking(_chat(content))


def _shrink(data):
    """Картинку — в JPEG не больше MAX_IMAGE_SIDE: меньше токенов, быстрее загрузка.
    Возвращает (байты, mime). Без Pillow или если картинка не открылась — как есть, если не слишком большая."""
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(data))
        im = im.convert("RGB")
        if max(im.size) > MAX_IMAGE_SIDE:
            im.thumbnail((MAX_IMAGE_SIDE, MAX_IMAGE_SIDE))
        out = io.BytesIO()
        im.save(out, "JPEG", quality=85)
        return out.getvalue(), "image/jpeg"
    except Exception as e:
        log.info("картинку не уменьшил (%s), отправляю как есть", e)
    if len(data) > 5 * 1024 * 1024:
        return None, None
    mime = "image/png" if data[:8] == b"\x89PNG\r\n\x1a\n" else "image/webp" if data[8:12] == b"WEBP" else "image/jpeg"
    return data, mime


def read_booking_image(data, caption="", today=None):
    """Скриншот брони → поля брони (dict, может быть пустым)."""
    if not enabled():
        return {}
    img, mime = _shrink(data)
    if not img:
        return {}
    prompt = _prompt(today)
    if caption:
        prompt += "\n\nПодпись пользователя к картинке:\n" + redact(caption)[:1000]
    content = [
        {"type": "text", "text": prompt},
        {"type": "image_url", "image_url": {"url": f"data:{mime};base64," + base64.b64encode(img).decode()}},
    ]
    return _clean_booking(_chat(content, timeout=90))


# ---------- цена на странице отеля

PRICE_PROMPT = """Это страница отеля на сайте бронирования ({site}), открытая на даты {checkin} — {checkout} ({nights} ноч.).
{source}
Бронь клиента:
отель: {hotel}{address}
номер: {room}
питание: {meal}
гостей: {guests}
бесплатная отмена: {cancel}
заплачено: {paid} {currency} за весь срок.

Найди текущую цену ТОГО ЖЕ варианта: тот же тип номера, то же питание, тариф с бесплатной отменой.
Верни JSON:
"hotel_matches": true/false — это страница того же отеля (название и адрес/город совпадают)?
"sold_out": true, если этого номера на эти даты нет в продаже
"price": цена этого варианта, число как на странице, или null
"per_night": true, если эта цена за одну ночь, а не за весь срок
"room_found": true, если есть именно этот тип номера (или очевидно тот же под другим названием)
"free_cancel": true/false/null — у тарифа с этой ценой бесплатная отмена?
"meal": питание тарифа с этой ценой: одно из {meals} или null
"currency": валюта цены (ISO)
"quote": точная строка со страницы, где написана цена
Не выдумывай: чего не видно — null."""


def _tiles(screenshot, ys, max_tiles=3, tile_h=1600):
    """Нарезать длинный скриншот страницы на куски, где больше всего цен, — модель читает их как картинки."""
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(screenshot)).convert("RGB")
    except Exception:
        return []
    w, h = im.size
    if not ys:
        ys = [0]
    starts = []
    for y in sorted(ys):
        top = max(0, min(y - 200, h - tile_h))
        if not starts or top >= starts[-1][0] + tile_h:
            starts.append([top, 0])
        starts[-1][1] += 1
    best = sorted(starts, key=lambda t: -t[1])[:max_tiles]
    out = []
    for top, _ in sorted(best):
        tile = im.crop((0, top, w, min(h, top + tile_h)))
        buf = io.BytesIO()
        tile.save(buf, "JPEG", quality=75)
        out.append(buf.getvalue())
    return out


def check_page(page_text, b, nights, meal_text, site="", images=None):
    """Цена того же варианта на странице отеля + совпадает ли отель и условия.
    images — куски скриншота страницы (если цена нарисована и в тексте её нет).
    Возвращает dict (см. PRICE_PROMPT) или None."""
    if not enabled() or not (page_text or images):
        return None
    keys = b.keys() if hasattr(b, "keys") else b
    get = lambda k: b[k] if k in keys else None  # noqa: E731
    content = PRICE_PROMPT.format(
        site=site or "сайт", checkin=get("checkin"), checkout=get("checkout"), nights=nights,
        source="Ниже — куски скриншота страницы." if images else "Ниже — текст страницы.",
        hotel=get("hotel"), address=f", {get('address') or get('city')}" if (get("address") or get("city")) else "",
        room=get("room") or "не указан", meal=meal_text, guests=get("guests") or "не указано",
        cancel=f"да, до {get('cancel_until')}" if get("cancel_until") else "неизвестно",
        paid=get("paid_price"), currency=get("currency") or "RUB", meals=", ".join(MEALS))
    if images:
        parts = [{"type": "text", "text": content + "\n\nТекст страницы (может быть неполным):\n"
                  + redact(page_text or "")[:3000]}]
        parts += [{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(i).decode()}}
                  for i in images]
        return _chat(parts, max_tokens=400, timeout=120)
    return _chat(content + "\n\nСтраница:\n" + redact(page_text)[:MAX_TEXT], max_tokens=400)


# ---------- агент в браузере

AGENT_PROMPT = """Ты управляешь браузером на сайте бронирования отелей. Задача:
{goal}

Ты НИЧЕГО не бронируешь, не платишь, не входишь в аккаунт и не вводишь личные данные.
Сейчас открыто: {url} — «{title}»
Что уже сделано: {history}

Элементы страницы (номер, тип, подпись, ссылка):
{elements}

Текст страницы (начало):
{text}

На картинке — то, что сейчас видно на экране.
Ответь JSON с одним следующим действием:
{{"action": "type", "id": N, "text": "...", "enter": false}} — ввести текст в поле (поиск: название отеля и город);
{{"action": "click", "id": N}} — нажать (подсказку, отель в результатах, дату в календаре, кнопку «Найти»/«Показать цены»);
{{"action": "goto", "url": "..."}} — открыть ссылку этого же сайта;
{{"action": "scroll"}} — прокрутить вниз;  {{"action": "back"}} — назад;
{{"action": "done"}} — задача выполнена (условие из задачи видно на экране);
{{"action": "fail", "reason": "..."}} — сделать нельзя (отеля на сайте нет, капча, сайт не работает).
Не повторяй одно и то же действие больше двух раз подряд."""


def agent_step(goal, snap):
    """Один шаг агента: снимок страницы → действие (dict) или None."""
    if not enabled():
        return None
    els = "\n".join(f"[{i}] {tag} «{label}»" + (f" → {href}" if href else "") for i, tag, label, href in snap["elements"])
    text = AGENT_PROMPT.format(goal=goal, url=snap["url"], title=snap.get("title", ""),
                               history="; ".join(snap.get("history") or []) or "ничего",
                               elements=els or "— нет —", text=redact(snap.get("text") or "")[:2500])
    content = [{"type": "text", "text": text}]
    shot = snap.get("screenshot")
    if shot:
        img, mime = _shrink(shot)
        if img:
            content.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64," + base64.b64encode(img).decode()}})
    return _chat(content, max_tokens=200, timeout=90)


def merge(d, ai, prefer_ai=False, override=()):
    """Добавить в разбор d поля от модели. prefer_ai — модель главнее (картинка, PDF: вёрстка путает правила),
    иначе только заполняет пропуски и поля из override (разобраны, но подозрительны).
    Цена переносится вместе со своей валютой."""
    if not ai:
        return d
    for k, v in ai.items():
        if k == "currency":
            continue
        if prefer_ai or not d.get(k) or k in override:
            if k == "price":
                d.pop("currency", None)
                if ai.get("currency"):
                    d["currency"] = ai["currency"]
            d[k] = v
    if d.get("cancel_until"):
        d.pop("non_refundable", None)
    if d.get("checkin") and d.get("checkout"):
        d.pop("dates_reversed", None)
    d["ai"] = True
    return d


def diagnose():
    """Пошаговая проверка связи с моделью: что именно не так. Ключ не печатается."""
    base = config.LLM_API_URL.rstrip("/")
    print(f"API: {base}, модель: {config.LLM_MODEL}, путь: {config.LLM_PROXY or 'напрямую'}")
    if not enabled():
        print("!! LLM_API_KEY не задан — нейросеть выключена.")
        return False

    def get(path, auth=True):
        h = {"Authorization": f"Bearer {config.LLM_API_KEY}"} if auth else {}
        req = urllib.request.Request(base + path, headers=h)
        try:
            with _opener()(req, timeout=30) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    try:
        code, body = get("/models", auth=False)
    except Exception as e:
        print(f"!! 1. Связи с API нет: {e}")
        if config.LLM_PROXY:
            print("   Проверьте доступность выбранного API в вашем окружении.")
        return False
    print(f"ок 1. Связь с API есть (код {code})")
    try:
        ids = {m["id"] for m in json.loads(body)["data"]}
    except Exception:
        ids = set()
    if ids and config.LLM_MODEL not in ids:
        similar = sorted(i for i in ids if "qwen" in i and "vl" in i)[:15]
        print(f"!! 2. Модели {config.LLM_MODEL} нет. Похожие: {', '.join(similar) or '—'}")
        print("   Впишите одну из них в .env: LLM_MODEL=... и перезапустите: docker compose up -d")
        return False
    print("ок 2. Модель есть" if ids else "?? 2. Список моделей не получил, пробую так")

    code, body = get("/key") if "openrouter" in base else (200, b"")
    if code == 401:
        print("!! 3. Ключ не принят (401). Создайте новый на openrouter.ai → Keys и укажите его в LLM_API_KEY")
        return False
    if code == 200 and body:
        try:
            info = json.loads(body).get("data", {})
            print(f"ок 3. Ключ принят; потрачено ${info.get('usage', 0)}, лимит {info.get('limit') or 'нет'}")
        except Exception:
            print("ок 3. Ключ принят")

    sample = ("Бронирование подтверждено. Отель «Тестовый», Казань, ул. Баумана, 1. Номер: Стандарт. "
              "Заезд 10.12.2030, выезд 12.12.2030. Итого 9 800 ₽. Бесплатная отмена до 08.12.2030.")
    body = {"model": config.LLM_MODEL, "max_tokens": 300, "temperature": 0,
            "messages": [{"role": "user", "content": _prompt() + "\n\nДокумент:\n" + sample}]}
    req = urllib.request.Request(base + "/chat/completions", data=json.dumps(body, ensure_ascii=False).encode(),
                                 headers={"Content-Type": "application/json",
                                          "Authorization": f"Bearer {config.LLM_API_KEY}"})
    try:
        with _opener()(req, timeout=90) as r:
            resp = json.loads(r.read())
    except urllib.error.HTTPError as e:
        msg = e.read().decode(errors="replace")[:400]
        hint = {402: "на балансе нет денег — пополните Credits на openrouter.ai",
                403: "провайдер отказал (регион или модерация) — попробуйте другую модель в LLM_MODEL",
                404: "модель не найдена — проверьте LLM_MODEL",
                429: "слишком много запросов — подождите минуту"}.get(e.code, "")
        print(f"!! 4. Модель ответила ошибкой {e.code}: {msg}")
        if hint:
            print("   " + hint)
        return False
    except Exception as e:
        print(f"!! 4. Запрос к модели не прошёл: {e}")
        return False
    text = (resp.get("choices") or [{}])[0].get("message", {}).get("content") or ""
    got = _clean_booking(_chat_json(text))
    print("ок 4. Модель ответила:\n" + json.dumps(got, ensure_ascii=False, indent=1))
    if got.get("price") != 9800:
        print("?? Ответ странный, но связь работает. Сырой ответ: " + text[:300])
    return True


def _chat_json(text):
    m = re.search(r"\{.*\}", text or "", re.S)
    try:
        return json.loads(m.group(0)) if m else None
    except ValueError:
        return None


if __name__ == "__main__":
    # Проверка после настройки: python -m app.llm
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    raise SystemExit(0 if diagnose() else 1)
