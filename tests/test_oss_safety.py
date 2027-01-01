import unittest
from app.browser import allowed_url

class UrlSafetyTest(unittest.TestCase):
    def test_supported_https(self):
        self.assertTrue(allowed_url("https://www.booking.com/hotel/test.html"))
    def test_rejects_untrusted_targets(self):
        for u in ("http://www.booking.com", "https://booking.com.evil.example",
                  "https://localhost/", "https://127.0.0.1/", "https://booking.com:8000/",
                  "https://user:secret@booking.com/", "file:///etc/passwd",
                  "https://169.254.169.254/latest/meta-data"):
            self.assertFalse(allowed_url(u), u)
