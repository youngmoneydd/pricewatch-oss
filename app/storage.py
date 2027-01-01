"""SQLite: брони, история проверок, черновики."""
import json
import sqlite3
import threading
from datetime import datetime, timedelta
from pathlib import Path

_lock = threading.RLock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS bookings (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id         INTEGER NOT NULL,
    username        TEXT,
    platform        TEXT,
    hotel           TEXT,
    address         TEXT,           -- как в брони: «Jumeirah Beach Road, Дубай»
    city            TEXT,
    room            TEXT,
    url             TEXT,
    checkin         TEXT,           -- YYYY-MM-DD
    checkout        TEXT,
    guests          INTEGER,
    meal            TEXT,           -- nomeal|breakfast|half-board|full-board|all-inclusive, NULL — не знаем
    paid_price      INTEGER NOT NULL, -- текущая база для сравнения
    currency        TEXT,           -- NULL — рубли; иначе код валюты брони (EUR, AED, PLN…)
    original_price  INTEGER NOT NULL, -- цена из первой брони
    cancel_until    TEXT,           -- YYYY-MM-DD, до какого дня бесплатная отмена
    connector       TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'active', -- active|stopped|expired
    raw_text        TEXT,
    best_seen_price INTEGER,
    notified_price  INTEGER,        -- о какой цене уже сообщили (чтобы не спамить)
    next_check_at   TEXT,
    created_at      TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS checks (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    booking_id  INTEGER NOT NULL,
    checked_at  TEXT NOT NULL,
    price       INTEGER,            -- NULL = нет в наличии / не нашли
    available   INTEGER NOT NULL,
    source      TEXT,
    note        TEXT
);
CREATE TABLE IF NOT EXISTS savings (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    booking_id  INTEGER NOT NULL,
    old_price   INTEGER NOT NULL,
    new_price   INTEGER NOT NULL,
    created_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS drafts (
    chat_id     INTEGER PRIMARY KEY,
    data        TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS users (
    chat_id     INTEGER PRIMARY KEY,
    referrer    INTEGER,            -- кто пригласил (chat_id), NULL — пришёл сам
    bonus       INTEGER NOT NULL DEFAULT 0, -- отслеживания, полученные за приглашения
    used        INTEGER NOT NULL DEFAULT 0, -- сколько броней поставлено на слежение
    rewarded    INTEGER NOT NULL DEFAULT 0, -- пригласившему уже начислен бонус за этого человека
    created_at  TEXT NOT NULL
);
"""


def now():
    return datetime.now().replace(microsecond=0)


class Storage:
    def __init__(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        with _lock:
            self.db.executescript(SCHEMA)
            # колонки, добавленные после первого запуска
            cols = {r[1] for r in self.db.execute("PRAGMA table_info(bookings)")}
            for col in ("meal", "address", "city", "currency"):
                if col not in cols:
                    self.db.execute(f"ALTER TABLE bookings ADD COLUMN {col} TEXT")
            self.db.commit()
        if self.kv_get("testers") is None:  # первый запуск с тестировщиками — берём начальный список из настроек
            from . import config
            self.set_testers(config.TEST_USER_IDS)

    # --- generic
    def _q(self, sql, args=(), one=False):
        with _lock:
            cur = self.db.execute(sql, args)
            rows = cur.fetchall()
            self.db.commit()
            return (rows[0] if rows else None) if one else rows

    def kv_get(self, k, default=None):
        r = self._q("SELECT v FROM kv WHERE k=?", (k,), one=True)
        return r["v"] if r else default

    def kv_set(self, k, v):
        self._q("INSERT OR REPLACE INTO kv(k,v) VALUES(?,?)", (k, str(v)))

    # --- админы, добавленные через бота (главные — в ADMIN_IDS в .env)
    def extra_admins(self):
        try:
            return {int(x) for x in json.loads(self.kv_get("admins", "[]"))}
        except (ValueError, TypeError):
            return set()

    def set_extra_admins(self, ids):
        self.kv_set("admins", json.dumps(sorted(ids)))

    # --- пользователи: бесплатные отслеживания и приглашения (app/referral.py)
    def user(self, chat_id):
        return self._q("SELECT * FROM users WHERE chat_id=?", (chat_id,), one=True)

    def ensure_user(self, chat_id, referrer=None):
        self._q("INSERT OR IGNORE INTO users(chat_id, referrer, created_at) VALUES(?,?,?)",
                (chat_id, referrer, now().isoformat()))

    def add_used(self, chat_id):
        self._q("UPDATE users SET used=used+1 WHERE chat_id=?", (chat_id,))

    def add_bonus(self, chat_id, n):
        self._q("UPDATE users SET bonus=bonus+? WHERE chat_id=?", (n, chat_id))

    def mark_rewarded(self, chat_id):
        self._q("UPDATE users SET rewarded=1 WHERE chat_id=?", (chat_id,))

    def invited(self, chat_id):
        """Сколько друзей пришло по ссылке и сколько из них поставили бронь на слежение."""
        r = self._q("SELECT COUNT(*) n, COALESCE(SUM(rewarded),0) done FROM users WHERE referrer=?", (chat_id,), one=True)
        return r["n"], r["done"]

    # --- тестировщики: их брони не видят админы и статистика
    def testers(self):
        try:
            return {int(x) for x in json.loads(self.kv_get("testers", "[]"))}
        except (ValueError, TypeError):
            return set()

    def set_testers(self, ids):
        self.kv_set("testers", json.dumps(sorted(ids)))

    def is_tester(self, chat_id):
        return chat_id in self.testers()

    def _real(self, alias=""):
        """Условие SQL «не тестовая бронь»."""
        ids = ",".join(str(int(i)) for i in self.testers())
        return f"{alias}chat_id NOT IN ({ids})" if ids else "1=1"

    def chat_by_username(self, username):
        r = self._q("SELECT chat_id FROM bookings WHERE lower(username)=lower(?) ORDER BY id DESC LIMIT 1",
                    (username.lstrip("@"),), one=True)
        return r["chat_id"] if r else None

    # --- drafts
    def get_draft(self, chat_id):
        r = self._q("SELECT data FROM drafts WHERE chat_id=?", (chat_id,), one=True)
        return json.loads(r["data"]) if r else None

    def save_draft(self, chat_id, data):
        self._q("INSERT OR REPLACE INTO drafts(chat_id,data) VALUES(?,?)",
                (chat_id, json.dumps(data, ensure_ascii=False)))

    def drop_draft(self, chat_id):
        self._q("DELETE FROM drafts WHERE chat_id=?", (chat_id,))

    # --- bookings
    def add_booking(self, chat_id, username, d, connector):
        with _lock:
            cur = self.db.execute(
                """INSERT INTO bookings(chat_id,username,platform,hotel,address,city,room,url,checkin,checkout,
                   guests,meal,paid_price,original_price,currency,cancel_until,connector,raw_text,next_check_at,created_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (chat_id, username, d.get("platform"), d.get("hotel"), d.get("address"), d.get("city"),
                 d.get("room"), d.get("url"),
                 d.get("checkin"), d.get("checkout"), d.get("guests"), d.get("meal"), d["price"], d["price"], d.get("currency"),
                 d.get("cancel_until"), connector, d.get("raw_text"),
                 now().isoformat(), now().isoformat()))
            self.db.commit()
            return cur.lastrowid

    def booking(self, bid):
        return self._q("SELECT * FROM bookings WHERE id=?", (bid,), one=True)

    def user_bookings(self, chat_id, only_active=True):
        sql = "SELECT * FROM bookings WHERE chat_id=?"
        if only_active:
            sql += " AND status='active'"
        return self._q(sql + " ORDER BY checkin", (chat_id,))

    def due_bookings(self):
        return self._q("SELECT * FROM bookings WHERE status='active' AND next_check_at<=?",
                       (now().isoformat(),))

    def active_bookings(self, with_tests=False):
        sql = "SELECT * FROM bookings WHERE status='active'"
        return self._q(sql if with_tests else sql + " AND " + self._real())

    def set_status(self, bid, status):
        self._q("UPDATE bookings SET status=? WHERE id=?", (status, bid))

    def schedule_next(self, bid, hours):
        self._q("UPDATE bookings SET next_check_at=? WHERE id=?",
                ((now() + timedelta(hours=hours)).isoformat(), bid))

    def update(self, bid, **fields):
        keys = ", ".join(f"{k}=?" for k in fields)
        self._q(f"UPDATE bookings SET {keys} WHERE id=?", (*fields.values(), bid))

    def delete_bookings(self, chat_id, ids):
        """Удалить брони человека насовсем (с проверками и экономией). Чужие id молча пропускаются.
        Возвращает список удалённых id."""
        ids = [int(i) for i in ids][:200]
        if not ids:
            return []
        marks = ",".join("?" * len(ids))
        with _lock:
            own = [r[0] for r in self.db.execute(
                f"SELECT id FROM bookings WHERE chat_id=? AND id IN ({marks})", (chat_id, *ids))]
            if own:
                m = ",".join("?" * len(own))
                self.db.execute(f"DELETE FROM checks WHERE booking_id IN ({m})", own)
                self.db.execute(f"DELETE FROM savings WHERE booking_id IN ({m})", own)
                self.db.execute(f"DELETE FROM bookings WHERE id IN ({m})", own)
                self.db.execute(f"DELETE FROM kv WHERE k IN ({','.join('?' * len(own))})",
                                [f"found_url:{i}" for i in own])
            self.db.commit()
        return own

    # --- checks
    def add_check(self, bid, price, available, source, note=None):
        self._q("INSERT INTO checks(booking_id,checked_at,price,available,source,note) VALUES(?,?,?,?,?,?)",
                (bid, now().isoformat(), price, int(bool(available)), source, note))
        if price is not None:
            b = self.booking(bid)
            if b["best_seen_price"] is None or price < b["best_seen_price"]:
                self.update(bid, best_seen_price=price)

    def checks(self, bid, limit=10):
        return self._q("SELECT * FROM checks WHERE booking_id=? ORDER BY id DESC LIMIT ?", (bid, limit))

    # --- savings
    def add_saving(self, bid, old, new):
        self._q("INSERT INTO savings(booking_id,old_price,new_price,created_at) VALUES(?,?,?,?)",
                (bid, old, new, now().isoformat()))

    def stats(self):
        real = self._real()
        total = self._q(f"SELECT COUNT(*) c, COUNT(DISTINCT chat_id) u FROM bookings WHERE {real}", one=True)
        active = self._q(f"SELECT COUNT(*) c FROM bookings WHERE status='active' AND {real}", one=True)["c"]
        dropped = self._q(
            f"""SELECT COUNT(*) c FROM bookings WHERE best_seen_price IS NOT NULL
               AND best_seen_price <= original_price - ? AND {real}""", (1,), one=True)["c"]
        mine = f"booking_id IN (SELECT id FROM bookings WHERE {real})"
        sav = self._q(f"SELECT COUNT(*) c, COALESCE(SUM(old_price-new_price),0) s FROM savings WHERE {mine}", one=True)
        checks = self._q(f"SELECT COUNT(*) c FROM checks WHERE {mine}", one=True)["c"]
        return {"bookings": total["c"], "users": total["u"], "active": active,
                "with_drop": dropped, "rebooked": sav["c"], "saved_rub": sav["s"], "checks": checks}
