"""Запросы к Telegram через SOCKS5-прокси (туннель): проверяем на локальных серверах без сети."""
import http.server
import os
import socket
import ssl
import struct
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.telegram import Telegram, socks5_connect  # noqa: E402


def serve(sock, handler):
    def loop():
        while True:
            try:
                c, _ = sock.accept()
            except OSError:
                return
            threading.Thread(target=handler, args=(c,), daemon=True).start()
    threading.Thread(target=loop, daemon=True).start()


class FakeSocks:
    """Минимальный SOCKS5: запоминает, куда просили соединиться, и ведёт на локальный порт."""

    def __init__(self, target_port):
        self.asked = []
        self.target = target_port
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen()
        self.port = self.sock.getsockname()[1]
        serve(self.sock, self.handle)

    def handle(self, c):
        c.recv(3)
        c.sendall(b"\x05\x00")
        head = c.recv(4)
        name = c.recv(c.recv(1)[0]).decode()
        port = struct.unpack(">H", c.recv(2))[0]
        self.asked.append((head[3], name, port))
        up = socket.create_connection(("127.0.0.1", self.target))
        c.sendall(b"\x05\x00\x00\x01" + socket.inet_aton("0.0.0.0") + b"\x00\x00")

        def pipe(a, b):
            try:
                while (d := a.recv(65536)):
                    b.sendall(d)
            except OSError:
                pass
            finally:
                b.close()
        threading.Thread(target=pipe, args=(c, up), daemon=True).start()
        pipe(up, c)


def self_signed(host):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(1).not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]), False).sign(key, hashes.SHA256()))
    d = tempfile.mkdtemp()
    cp, kp = os.path.join(d, "c.pem"), os.path.join(d, "k.pem")
    with open(cp, "wb") as f:
        f.write(cert.public_bytes(serialization.Encoding.PEM))
    with open(kp, "wb") as f:
        f.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                  serialization.NoEncryption()))
    return cp, kp


class SocksTest(unittest.TestCase):
    def test_hostname_is_resolved_by_proxy(self):
        echo = socket.socket()
        echo.bind(("127.0.0.1", 0))
        echo.listen()
        serve(echo, lambda c: c.sendall(c.recv(100)))
        proxy = FakeSocks(echo.getsockname()[1])
        s = socks5_connect("127.0.0.1", proxy.port, "api.telegram.org", 443, 5)
        s.sendall(b"ping")
        self.assertEqual(s.recv(4), b"ping")
        self.assertEqual(proxy.asked, [(3, "api.telegram.org", 443)])  # 3 = доменное имя

    def test_telegram_call_through_proxy(self):
        try:
            cp, kp = self_signed("api.telegram.org")
        except ImportError:
            self.skipTest("нет cryptography")

        class H(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                body = b'{"ok": true, "result": {"username": "pw_bot", "path": "%s"}}' % self.path.encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        httpd = http.server.HTTPServer(("127.0.0.1", 0), H)
        sctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        sctx.load_cert_chain(cp, kp)
        httpd.socket = sctx.wrap_socket(httpd.socket, server_side=True)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        proxy = FakeSocks(httpd.server_address[1])

        real = ssl.create_default_context
        with mock.patch("ssl.create_default_context", lambda *a, **k: real(cafile=cp)):
            tg = Telegram("TOKEN", api_url="https://api.telegram.org", proxy=f"socks5://127.0.0.1:{proxy.port}")
            me = tg.call("getMe", timeout=10)
        httpd.shutdown()
        self.assertEqual(me, {"username": "pw_bot", "path": "/botTOKEN/getMe"})
        self.assertEqual(proxy.asked[0][1:], ("api.telegram.org", 443))


if __name__ == "__main__":
    unittest.main()
