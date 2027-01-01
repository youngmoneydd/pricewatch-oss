"""Минимальный клиент Telegram Bot API без внешних библиотек."""
import http.client
import json
import logging
import socket
import ssl
import struct
import time
import uuid
import urllib.error
import urllib.parse
import urllib.request

from . import config

log = logging.getLogger("tg")


def socks5_connect(proxy_host, proxy_port, host, port, timeout):
    """TCP-соединение с host:port через SOCKS5 (без пароля). Имя хоста резолвит сам прокси."""
    s = socket.create_connection((proxy_host, proxy_port), timeout=timeout)
    try:
        s.sendall(b"\x05\x01\x00")
        if s.recv(2) != b"\x05\x00":
            raise OSError("SOCKS5: прокси не принял подключение")
        name = host.encode("idna")
        s.sendall(b"\x05\x01\x00\x03" + bytes([len(name)]) + name + struct.pack(">H", port))
        head = s.recv(4)
        if len(head) < 4 or head[1] != 0:
            raise OSError(f"SOCKS5: прокси не смог соединиться с {host}:{port} (код {head[1] if len(head) > 1 else '?'})")
        rest = {1: 4, 4: 16}.get(head[3])
        if rest is None:
            rest = s.recv(1)[0]
        s.recv(rest + 2)
        return s
    except Exception:
        s.close()
        raise


def socks5_opener(proxy_url):
    """urllib-opener, который ходит по HTTPS через SOCKS5-прокси, например socks5://tunnel:1080."""
    u = urllib.parse.urlsplit(proxy_url)
    phost, pport = u.hostname, u.port or 1080

    class Conn(http.client.HTTPSConnection):
        def connect(self):
            sock = socks5_connect(phost, pport, self.host, self.port, self.timeout)
            self.sock = self._context.wrap_socket(sock, server_hostname=self.host)

    class Handler(urllib.request.HTTPSHandler):
        def https_open(self, req):
            return self.do_open(Conn, req, context=ssl.create_default_context())

    # ProxyHandler({}) — не подмешивать системные HTTP(S)_PROXY поверх нашего туннеля
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), Handler())


class Telegram:
    def __init__(self, token, api_url=None, proxy=None):
        self.api = api_url or config.API_URL
        self.token = token
        self.base = f"{self.api}/bot{token}/"
        proxy = config.TELEGRAM_PROXY if proxy is None else proxy
        # Только запросы к Telegram идут через прокси; сайты отелей бот открывает напрямую
        self.urlopen = socks5_opener(proxy).open if proxy else (lambda *a, **k: urllib.request.urlopen(*a, **k))

    def call(self, method, timeout=70, **params):
        data = json.dumps({k: v for k, v in params.items() if v is not None}).encode()
        req = urllib.request.Request(self.base + method, data=data,
                                     headers={"Content-Type": "application/json"})
        try:
            with self.urlopen(req, timeout=timeout) as r:
                body = json.loads(r.read())
        except urllib.error.HTTPError as e:
            body = json.loads(e.read() or b"{}")
        if not body.get("ok"):
            raise RuntimeError(f"{method}: {body.get('description')}")
        return body["result"]

    def send(self, chat_id, text, reply_markup=None):
        try:
            return self.call("sendMessage", chat_id=chat_id, text=text[:4096],
                             reply_markup=reply_markup, disable_web_page_preview=True)
        except Exception:
            log.exception("send to %s failed", chat_id)

    def download(self, file_id, max_bytes=20 * 1024 * 1024):
        """Скачать файл, присланный пользователем (фото, PDF)."""
        info = self.call("getFile", timeout=30, file_id=file_id)
        if info.get("file_size", 0) > max_bytes:
            raise ValueError("file too big")
        url = f"{self.api}/file/bot{self.token}/{info['file_path']}"
        with self.urlopen(url, timeout=60) as r:
            return r.read(max_bytes + 1)

    def upload(self, method, fields, files, timeout=120):
        """Вызов с файлами (multipart, без внешних библиотек). fields: {имя: значение},
        словари и списки уходят как JSON; files: {имя: (имя_файла, байты)}."""
        boundary = uuid.uuid4().hex
        parts = []
        for k, v in fields.items():
            if v is None:
                continue
            v = json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else str(v)
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
        for k, (filename, data) in files.items():
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"; filename="{filename}"\r\n'
                         f"Content-Type: application/octet-stream\r\n\r\n".encode() + data + b"\r\n")
        parts.append(f"--{boundary}--\r\n".encode())
        req = urllib.request.Request(self.base + method, data=b"".join(parts),
                                     headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        try:
            with self.urlopen(req, timeout=timeout) as r:
                body = json.loads(r.read())
        except urllib.error.HTTPError as e:
            body = json.loads(e.read() or b"{}")
        if not body.get("ok"):
            raise RuntimeError(f"{method}: {body.get('description')}")
        return body["result"]

    def send_document(self, chat_id, filename, data, caption=None):
        """Отправить файл (скриншот, архив)."""
        try:
            return self.upload("sendDocument", {"chat_id": chat_id, "caption": (caption or "")[:1000]},
                               {"document": (filename, data)})
        except Exception:
            log.exception("send_document to %s failed", chat_id)

    def typing(self, chat_id):
        try:
            self.call("sendChatAction", timeout=10, chat_id=chat_id, action="typing")
        except Exception:
            pass

    def answer_cb(self, cb_id, text=None, alert=False):
        try:
            self.call("answerCallbackQuery", callback_query_id=cb_id, text=text, show_alert=alert)
        except Exception:
            pass

    def edit_text(self, chat_id, message_id, text, reply_markup=None):
        """Заменить текст и кнопки сообщения (экраны «Мои брони»). Не вышло — шлём новым сообщением."""
        try:
            return self.call("editMessageText", chat_id=chat_id, message_id=message_id, text=text[:4096],
                             reply_markup=reply_markup or {"inline_keyboard": []}, disable_web_page_preview=True)
        except RuntimeError as e:
            if "not modified" in str(e):
                return None
            return self.send(chat_id, text, reply_markup)
        except Exception:
            return self.send(chat_id, text, reply_markup)

    def edit_markup(self, chat_id, message_id):
        try:
            self.call("editMessageReplyMarkup", chat_id=chat_id, message_id=message_id,
                      reply_markup={"inline_keyboard": []})
        except Exception:
            pass

    def updates(self, offset):
        while True:
            try:
                return self.call("getUpdates", offset=offset, timeout=50,
                                 allowed_updates=["message", "callback_query"])
            except Exception as e:
                log.warning("getUpdates: %s — повтор через 5 с", e)
                time.sleep(5)
