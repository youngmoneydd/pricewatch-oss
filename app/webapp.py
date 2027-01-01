"""Мини-приложение в Telegram: страница (app/webapp/) и небольшой API для неё.

Кто открыл приложение, узнаём по подписи Telegram (initData): Telegram подписывает данные
пользователя токеном бота, мы проверяем подпись — паролей и входа нет. Каждый видит и меняет
только свои брони.

API (заголовок X-Telegram-Init-Data — строка Telegram.WebApp.initData):
  GET  /api/bookings              — брони и история цен
  POST /api/delete  {"ids": [..]}  — удалить брони
  POST /api/status  {"id": N, "tracking": true|false} — следить снова / не следить

Сервер слушает WEBAPP_PORT внутри контейнера; для доступа извне настройте собственный HTTPS reverse proxy.
"""
import hashlib
import hmac
import json
import logging
import mimetypes
import threading
import time
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from . import config, referral
from .browser import with_dates
from .money import cur_of, significant
from .parser import MEALS

log = logging.getLogger("webapp")
STATIC = Path(__file__).parent / "webapp"
MAX_BODY = 16 * 1024
INIT_DATA_TTL = 24 * 3600


def verify_init_data(init_data, token=None, now=None, ttl=INIT_DATA_TTL):
    """Проверить подпись Telegram. Возвращает пользователя (dict с id) или None.
    https://core.telegram.org/bots/webapps#validating-data-received-via-the-mini-app"""
    token = token or config.BOT_TOKEN
    if not init_data or not token:
        return None
    try:
        pairs = dict(parse_qsl(init_data, keep_blank_values=True, strict_parsing=True))
    except ValueError:
        return None
    got = pairs.pop("hash", "")
    check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    want = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    if not got or not hmac.compare_digest(want, got):
        return None
    try:
        if (now or time.time()) - int(pairs.get("auth_date", 0)) > ttl:
            return None
        user = json.loads(pairs.get("user", "{}"))
        return user if isinstance(user, dict) and isinstance(user.get("id"), int) else None
    except (ValueError, TypeError):
        return None


def _d(iso):
    try:
        return date.fromisoformat(str(iso)[:10])
    except (TypeError, ValueError):
        return None


def booking_json(store, b, today=None):
    """Бронь в том виде, в каком её рисует приложение."""
    today = today or date.today()
    cur = cur_of(b)
    checks = list(reversed(store.checks(b["id"], 40)))  # старые → новые
    prices = [c["price"] for c in checks if c["price"] is not None]
    now = prices[-1] if prices else None
    cancel, created = _d(b["cancel_until"]), _d(b["created_at"])
    days_left = (cancel - today).days if cancel else None
    # длина шкалы — от бронирования до конца отмены, но не меньше двух недель: иначе у свежей брони
    # за 2 дня до срока шкала была бы полной
    ci, co = _d(b["checkin"]), _d(b["checkout"])
    total = max(days_left or 0, (cancel - created).days if cancel and created else 0, 14)
    if b["status"] == "stopped":
        status = "paused"
    elif b["status"] == "expired" or (days_left is not None and days_left < 0) or (ci and ci <= today):
        status = "expired"   # срок прошёл, а обход ещё не перевёл бронь в «закончилась»
    elif now is not None and significant(b["paid_price"], now, cur):
        status = "dropped"
    elif days_left is not None and days_left <= 3:
        status = "soon"
    else:
        status = "tracking"
    url = b["url"]
    link = with_dates(url, b["platform"], b["checkin"], b["checkout"], b["guests"], cur) if url else None
    host = (urlsplit(url).hostname or "").removeprefix("www.") if url else ""
    return {
        "id": b["id"], "hotel": b["hotel"], "city": b["city"], "address": b["address"], "room": b["room"],
        "meal": MEALS.get(b["meal"]) if b["meal"] else None, "guests": b["guests"],
        "platform": b["platform"], "site": host, "link": link,
        "checkin": b["checkin"], "checkout": b["checkout"], "nights": (co - ci).days if ci and co else None,
        "paid": b["paid_price"], "now": now, "currency": cur, "status": status,
        "cancelUntil": b["cancel_until"], "daysLeft": days_left, "totalDays": total,
        "history": prices[-30:], "lastCheck": checks[-1]["checked_at"] if checks else None,
        "created": b["created_at"],
    }


def bookings_for(store, chat_id, today=None):
    rows = store.user_bookings(chat_id, only_active=False)
    order = {"active": 0, "stopped": 1, "expired": 2}
    rows = sorted(rows, key=lambda b: (order.get(b["status"], 3), b["checkin"] or ""))
    return [booking_json(store, b, today) for b in rows]


def set_tracking(store, chat_id, bid, tracking):
    b = store.booking(bid)
    if not b or b["chat_id"] != chat_id:
        return False
    if tracking and b["status"] == "stopped":
        store.set_status(bid, "active")
        store.update(bid, next_check_at=datetime.now().replace(microsecond=0).isoformat())  # проверить при ближайшем обходе
    elif not tracking and b["status"] == "active":
        store.set_status(bid, "stopped")
    return True


class Handler(BaseHTTPRequestHandler):
    store = None
    server_version = "PriceWatch"

    def log_message(self, fmt, *args):  # без шума в логе: только ошибки
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8", cache="no-store"):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def _user(self):
        user = verify_init_data(self.headers.get("X-Telegram-Init-Data", ""))
        if not user:
            self._send(401, {"error": "Откройте приложение из Telegram заново."})
        return user

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_BODY:
            return None
        try:
            return json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            return None

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/healthz":
            return self._send(200, {"ok": True})
        if path == "/api/bookings":
            user = self._user()
            if user:
                self.store.ensure_user(user["id"])
                self._send(200, {"bookings": bookings_for(self.store, user["id"]),
                                 "test": self.store.is_tester(user["id"]),
                                 "quota": referral.quota(self.store, user["id"]),
                                 "bonus": config.REFERRAL_BONUS,
                                 "invite": referral.invite_link(self.store, user["id"]),
                                 "share": referral.share_link(self.store, user["id"])})
            return
        name = "index.html" if path in ("/", "/index.html") else path.lstrip("/")
        f = (STATIC / name).resolve()
        if STATIC.resolve() not in f.parents or not f.is_file():
            return self._send(404, {"error": "not found"})
        ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype.endswith("javascript"):
            ctype += "; charset=utf-8"
        # index.html — всегда свежий; файлы со ссылкой ?v=… можно кэшировать
        self._send(200, f.read_bytes(), ctype, "no-cache" if name == "index.html" else "public, max-age=86400")

    def do_POST(self):
        path = urlsplit(self.path).path
        user = self._user()
        if not user:
            return
        body = self._body()
        if not isinstance(body, dict):
            return self._send(400, {"error": "bad request"})
        if path == "/api/delete":
            ids = body.get("ids") or []
            if not isinstance(ids, list) or not all(isinstance(i, int) for i in ids):
                return self._send(400, {"error": "bad ids"})
            done = self.store.delete_bookings(user["id"], ids)
            log.info("мини-приложение: %s удалил брони %s", user["id"], done)
            return self._send(200, {"deleted": done})
        if path == "/api/status":
            bid, tracking = body.get("id"), body.get("tracking")
            if not isinstance(bid, int) or not isinstance(tracking, bool):
                return self._send(400, {"error": "bad request"})
            if not set_tracking(self.store, user["id"], bid, tracking):
                return self._send(404, {"error": "Бронь не найдена"})
            b = self.store.booking(bid)
            return self._send(200, {"booking": booking_json(self.store, b)})
        self._send(404, {"error": "not found"})


def serve(store, port=None):
    """Запустить веб-сервер мини-приложения в фоне. Возвращает сервер (у тестов — чтобы остановить)."""
    handler = type("H", (Handler,), {"store": store})
    srv = ThreadingHTTPServer(("0.0.0.0", port if port is not None else config.WEBAPP_PORT), handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True, name="webapp").start()
    log.info("Мини-приложение: порт %s, адрес %s", srv.server_address[1], config.WEBAPP_URL or "не задан (WEBAPP_URL)")
    return srv
