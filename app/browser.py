"""Открыть страницу отеля в настоящем браузере (Chromium без окна) и забрать с неё
видимый текст, скриншот и JSON-ответы, которые страница подгружает сама.

Сайты бронирования рисуют цены JavaScript-ом, поэтому простой HTTP-запрос
их не видит — нужен браузер. Одна страница за раз (общий замок), чтобы не съесть
память дешёвого VPS.
"""
import json
import logging
import os
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import date
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

log = logging.getLogger("browser")
_lock = threading.Lock()

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36")
CAPTCHA_RE = re.compile(r"captcha|капч|подтвердите, что (вы|запросы)|вы не робот|are you a robot|"
                        r"access denied|доступ ограничен", re.I)


SUPPORTED_DOMAINS = ("ostrovok.ru", "otello.ru", "101hotels.com", "booking.com", "sutochno.ru", "tvil.ru", "agoda.com")

def allowed_url(url):
    """Restrict automated requests to explicit HTTPS hotel domains, no credentials or custom ports."""
    try:
        u = urlsplit(url)
        h = (u.hostname or "").lower().rstrip(".")
        return (u.scheme == "https" and not u.username and not u.password and u.port in (None, 443)
                and any(h == d or h.endswith("." + d) for d in SUPPORTED_DOMAINS))
    except (TypeError, ValueError):
        return False


class BrowserError(Exception):
    pass


@dataclass
class Page:
    url: str
    final_url: str = ""
    status: int = 0
    text: str = ""
    screenshot: bytes = b""
    json: list = field(default_factory=list)  # [(url, разобранный JSON)]
    seconds: float = 0.0
    price_ys: list = field(default_factory=list)  # где на скриншоте (по вертикали, px) написаны цены
    steps: list = field(default_factory=list)     # что делал агент (для админа и логов)


def _d(iso):
    return date.fromisoformat(iso) if iso else None


def with_dates(url, platform, checkin, checkout, guests=None, currency="RUB"):
    """Подставить в ссылку на отель даты и гостей брони — так сайт сразу покажет
    цены именно на эти даты. Для незнакомых площадок ссылка не меняется."""
    ci, co, g = _d(checkin), _d(checkout), guests or 2
    if not (url and ci and co):
        return url
    parts = urlsplit(url)
    q = dict(parse_qsl(parts.query, keep_blank_values=True))
    host = parts.netloc.lower()
    if "ostrovok" in host:
        q["dates"] = f"{ci:%d.%m.%Y}-{co:%d.%m.%Y}"
        q["guests"] = str(g)
    elif "travel.yandex" in host:
        q.update(checkinDate=ci.isoformat(), checkoutDate=co.isoformat(), adults=str(g))
    elif "sutochno" in host:
        q.update(arrival=ci.isoformat(), departure=co.isoformat(), guests_adults=str(g))
    elif "101hotels" in host:
        # проверено tools/site_probe.py: in/out подставляются в форму, in_date/out_date — нет
        q.update({"in": f"{ci:%d.%m.%Y}", "out": f"{co:%d.%m.%Y}", "adults": str(g)})
    elif "otello" in host:
        q.update(checkin=ci.isoformat(), checkout=co.isoformat(), adults=str(g))
    elif "booking.com" in host:
        q.update(checkin=ci.isoformat(), checkout=co.isoformat(), group_adults=str(g),
                 no_rooms="1", selected_currency=currency or "RUB")
    else:
        return url
    return urlunsplit(parts._replace(query=urlencode(q, safe=".,-")))


def _playwright():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise BrowserError("на сервере не установлен браузер (playwright). "
                           "Пересоберите бота: docker compose up -d --build")
    return sync_playwright


def _context(p):
    browser = p.chromium.launch(
        executable_path=os.environ.get("BROWSER_EXECUTABLE") or None,
        args=["--disable-dev-shm-usage"])
    ctx = browser.new_context(locale="ru-RU", timezone_id="Europe/Moscow", user_agent=UA,
                              viewport={"width": 1366, "height": 900})
    ctx.route("**/*", lambda route: route.continue_() if allowed_url(route.request.url) else route.abort())
    return browser, ctx


# Где на странице написаны цены: по этим местам нейросеть смотрит скриншот
_PRICE_YS_JS = r"""() => {
  const rx = /\d[\d\s\u00a0\u202f.,]{1,12}\s?(₽|руб|\$|€|£|zł|₸|₺|₾|USD|EUR|RUB)/;
  const ys = [];
  const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  let n;
  while ((n = w.nextNode()) && ys.length < 400) {
    if (!rx.test(n.textContent)) continue;
    const r = n.parentElement && n.parentElement.getBoundingClientRect();
    if (r && r.height > 0) ys.push(Math.round(r.top + window.scrollY));
  }
  return ys;
}"""


def _settle(page, settle_s):
    try:
        page.wait_for_load_state("networkidle", timeout=settle_s * 1000)
    except Exception:
        pass


def _finish(page, page_out, responses, scroll=True):
    """Снять с открытой страницы текст, скриншот, места цен и JSON-ответы."""
    if scroll:
        # список номеров часто подгружается при прокрутке
        for _ in range(8):
            page.mouse.wheel(0, 1400)
            page.wait_for_timeout(600)
        page.wait_for_timeout(1500)
    page_out.final_url = page.url
    page_out.text = page.inner_text("body")
    page_out.screenshot = page.screenshot(full_page=True, type="jpeg", quality=70)
    try:
        page_out.price_ys = page.evaluate(_PRICE_YS_JS)
    except Exception:
        page_out.price_ys = []
    for r in responses:
        ctype = (r.headers.get("content-type") or "").lower()
        if "json" not in ctype:
            continue
        try:
            body = r.body()
            if len(body) <= 3_000_000:
                page_out.json.append((r.url, json.loads(body)))
        except Exception:
            pass


def _blocked(page_out):
    if page_out.status in (403, 429) or (CAPTCHA_RE.search(page_out.text[:3000]) and len(page_out.text) < 3000):
        raise BrowserError(f"сайт не пустил браузер (HTTP {page_out.status}, похоже на капчу/защиту)")


def fetch(url, capture_json=False, settle_s=8):
    """Открыть страницу и вернуть Page. Бросает BrowserError (в т.ч. на капче)."""
    if not allowed_url(url):
        raise BrowserError("URL outside supported public booking domains")
    sync_playwright = _playwright()
    t0 = time.time()
    page_out = Page(url=url)
    with _lock, sync_playwright() as p:
        browser, ctx = _context(p)
        try:
            page = ctx.new_page()
            responses = []
            if capture_json:
                page.on("response", lambda r: responses.append(r))
            try:
                resp = page.goto(url, wait_until="domcontentloaded", timeout=45000)
            except Exception as e:
                raise BrowserError(f"страница не открылась: {str(e).splitlines()[0][:200]}")
            page_out.status = resp.status if resp else 0
            _settle(page, settle_s)
            _finish(page, page_out, responses)
        finally:
            browser.close()
    page_out.seconds = round(time.time() - t0, 1)
    _blocked(page_out)
    return page_out


# ---------- агент: нейросеть сама ходит по сайту (поиск отеля, выбор дат)

# Такие кнопки агенту даже не показываем: он ничего не бронирует, не платит и не входит в аккаунты
FORBIDDEN = re.compile(r"оплат|забронир|бронирую|book now|reserve|войти|вход\b|log ?in|sign ?in|регистрац|"
                       r"\bpay\b|купить|подписат|subscribe|выйти|log ?out", re.I)

_ELEMENTS_JS = r"""() => {
  document.querySelectorAll('[data-pw-i]').forEach(e => e.removeAttribute('data-pw-i'));
  const sel = 'a[href],button,input,select,textarea,[role=button],[role=option],[role=link],[role=tab],' +
              '[role=combobox],[role=gridcell],[role=menuitem],[data-date],[onclick],li[data-value]';
  const out = []; let i = 0;
  for (const el of document.querySelectorAll(sel)) {
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2 || r.bottom < 0 || r.top > window.innerHeight * 1.5) continue;
    const st = getComputedStyle(el);
    if (st.visibility === 'hidden' || st.display === 'none') continue;
    const label = (el.innerText || el.getAttribute('aria-label') || el.getAttribute('placeholder') ||
                   el.value || el.getAttribute('title') || el.getAttribute('data-date') || '')
                   .trim().replace(/\s+/g, ' ').slice(0, 90);
    if (!label && el.tagName !== 'INPUT') continue;
    el.setAttribute('data-pw-i', i);
    out.push([i, el.tagName.toLowerCase() + (el.type ? ':' + el.type : ''), label,
              (el.getAttribute('href') || '').slice(0, 120)]);
    if (++i >= 150) break;
  }
  return out;
}"""


def _site(host):
    parts = (host or "").lower().split(".")
    return ".".join(parts[-2:])


def agent(start_url, decide, max_steps=12, settle_s=5, time_limit_s=240):
    """Открыть start_url и дать нейросети действовать: decide(снимок) → действие.
    Снимок: {"url","title","text","elements":[(i, тег, подпись, href)],"screenshot": jpeg первого экрана, "history"}.
    Действия: {"action": "click", "id": i} | {"action": "type", "id": i, "text": "...", "enter": bool} |
              {"action": "goto", "url": "..."} (только этот же сайт) | {"action": "scroll"} | {"action": "back"} |
              {"action": "done"} | {"action": "fail", "reason": "..."}.
    Возвращает Page последней страницы (done) или бросает BrowserError (fail, капча, лимит шагов)."""
    if not allowed_url(start_url):
        raise BrowserError("URL outside supported public booking domains")
    sync_playwright = _playwright()
    t0 = time.time()
    page_out = Page(url=start_url)
    site = _site(urlsplit(start_url).hostname)
    with _lock, sync_playwright() as p:
        browser, ctx = _context(p)
        try:
            page = ctx.new_page()
            responses = []
            ctx.on("response", lambda r: responses.append(r))
            try:
                resp = page.goto(start_url, wait_until="domcontentloaded", timeout=45000)
            except Exception as e:
                raise BrowserError(f"страница не открылась: {str(e).splitlines()[0][:200]}")
            page_out.status = resp.status if resp else 0
            _settle(page, settle_s)
            if page_out.status in (403, 429):
                raise BrowserError("site refused browser access")
            history = []
            for step in range(max_steps):
                if time.time() - t0 > time_limit_s:
                    raise BrowserError(f"агент не уложился в {time_limit_s} с")
                text = page.inner_text("body")
                if CAPTCHA_RE.search(text[:3000]) and len(text) < 3000:
                    raise BrowserError("сайт показал капчу — агент остановился")
                try:
                    elements = [e for e in page.evaluate(_ELEMENTS_JS) if not FORBIDDEN.search(e[2])]
                except Exception:
                    elements = []
                snap = {"url": page.url, "title": page.title(), "text": text[:4000], "elements": elements,
                        "screenshot": page.screenshot(type="jpeg", quality=60), "history": list(history)}
                act = decide(snap) or {"action": "fail", "reason": "нейросеть не ответила"}
                a = act.get("action")
                history.append(_describe(act, elements))
                log.info("агент шаг %s: %s", step + 1, history[-1])
                if a == "done":
                    break
                if a == "fail":
                    page_out.steps = history
                    raise BrowserError(f"агент: {act.get('reason') or 'не получилось'}")
                try:
                    page = _act(ctx, page, act, elements, site)
                except BrowserError:
                    raise
                except Exception as e:
                    history[-1] += f" — не вышло: {str(e).splitlines()[0][:80]}"
                _settle(page, 3)
                page.wait_for_timeout(800)
            else:
                page_out.steps = history
                raise BrowserError(f"агент не справился за {max_steps} шагов")
            page_out.steps = history
            _finish(page, page_out, responses)
        finally:
            browser.close()
    page_out.seconds = round(time.time() - t0, 1)
    _blocked(page_out)
    return page_out


def _describe(act, elements):
    a = act.get("action")
    label = next((e[2] for e in elements if e[0] == act.get("id")), "")
    if a == "click":
        return f"нажал «{label}»"
    if a == "type":
        return f"ввёл «{act.get('text', '')}» в «{label}»" + (" + Enter" if act.get("enter") else "")
    if a == "goto":
        return f"открыл {act.get('url')}"
    return a or "?"


def _act(ctx, page, act, elements, site):
    a = act.get("action")
    ids = {e[0] for e in elements}
    if a in ("click", "type") and act.get("id") not in ids:
        raise ValueError("нет такого элемента")
    if a == "click":
        before = len(ctx.pages)
        page.locator(f'[data-pw-i="{act["id"]}"]').first.click(timeout=6000)
        page.wait_for_timeout(1500)
        if len(ctx.pages) > before:  # ссылка открылась в новой вкладке — переходим туда
            page = ctx.pages[-1]
            page.wait_for_load_state("domcontentloaded", timeout=30000)
    elif a == "type":
        loc = page.locator(f'[data-pw-i="{act["id"]}"]').first
        loc.click(timeout=6000)
        loc.fill("")
        loc.type(str(act.get("text", ""))[:100], delay=60)  # медленно — сайты подгружают подсказки
        page.wait_for_timeout(1500)
        if act.get("enter"):
            loc.press("Enter")
    elif a == "goto":
        url = str(act.get("url") or "")
        if _site(urlsplit(url).hostname) != site:
            raise ValueError("агенту можно ходить только по этому сайту")
        page.goto(url, wait_until="domcontentloaded", timeout=45000)
    elif a == "scroll":
        page.mouse.wheel(0, 800)
    elif a == "back":
        page.go_back(timeout=20000)
    return page
