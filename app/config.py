"""Настройки берутся из переменных окружения (файл .env на сервере)."""
import os


def _int(name, default):
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
# Telegram ID админов через запятую. Им приходят задания ручной проверки и /stats.
ADMIN_IDS = {int(x) for x in os.environ.get("ADMIN_IDS", "").replace(" ", "").split(",") if x}
DB_PATH = os.environ.get("DB_PATH", "data/pricewatch.db")

# Как часто проверять КАЖДУЮ отслеживаемую бронь (в часах).
CHECK_EVERY_HOURS = _int("CHECK_EVERY_HOURS", 24)
# Порог «заметного» снижения: сработает, если цена упала хотя бы на столько рублей
# И хотя бы на столько процентов.
MIN_DROP_RUB = _int("MIN_DROP_RUB", 500)
MIN_DROP_PCT = _int("MIN_DROP_PCT", 3)
# Какой коннектор проверяет цену по умолчанию (см. app/connectors).
# browser — автопроверка страницы отеля (если в брони есть ссылка), иначе ручная.
DEFAULT_CONNECTOR = os.environ.get("DEFAULT_CONNECTOR", "manual")
# 1 — автопроверка сама пишет клиенту о снижении цены; 0 — сначала присылает админу на подтверждение.
BROWSER_TRUST = _int("BROWSER_TRUST", 0)

API_URL = os.environ.get("TELEGRAM_API_URL", "https://api.telegram.org")
# Если Telegram заблокирован у хостинга: SOCKS5-прокси для запросов к нему, например socks5://tunnel:1080
#. Пусто — напрямую.
TELEGRAM_PROXY = os.environ.get("TELEGRAM_PROXY", "")

# Нейросеть (Qwen) для скриншотов, трудных писем и страниц отелей. Пустой ключ — выключена.
# Подходит любой OpenAI-совместимый API; по умолчанию OpenRouter (оплата по факту, без подписки).
LLM_API_KEY = os.environ.get("LLM_API_KEY", "")
LLM_API_URL = os.environ.get("LLM_API_URL", "https://openrouter.ai/api/v1")
LLM_MODEL = os.environ.get("LLM_MODEL", "qwen/qwen3-vl-30b-a3b-instruct")
# Если API недоступен с сервера напрямую — опционально, в собственном контролируемом окружении
LLM_PROXY = os.environ.get("LLM_PROXY", "")
# 1 — нейросеть сама ходит по сайтам: ищет отель без ссылки (или на другом сайте, если площадка закрыта)
# и выставляет даты, если сайт не взял их из ссылки. 0 — только читает брони и страницы.
LLM_AGENT = _int("LLM_AGENT", 0)

# Тестировщики: их брони не показываются админам и не идут в статистику. Это начальный список —
# дальше главный админ управляет им в боте: /testers, /addtester ID, /deltester ID.
TEST_USER_IDS = {int(x) for x in os.environ.get("TEST_USER_IDS", "").replace(" ", "").split(",") if x}

# Мини-приложение в Telegram: адрес, по которому его открывает Telegram (только https), и порт
# встроенного веб-сервера внутри контейнера (при необходимости используйте собственный HTTPS reverse proxy).
WEBAPP_URL = os.environ.get("WEBAPP_URL", "").rstrip("/")
WEBAPP_PORT = _int("WEBAPP_PORT", 8080)

# Партнёрское API Яндекс Путешествий: токен OAuth (на год) и, если выдан, clid Яндекс Дистрибуции.
# Пусто — брони с Яндекса проверяются как раньше (вручную). Токен задаёт оператор в окружении.
YANDEX_TRAVEL_TOKEN = os.environ.get("YANDEX_TRAVEL_TOKEN", "")
YANDEX_TRAVEL_CLID = os.environ.get("YANDEX_TRAVEL_CLID", "")
YANDEX_TRAVEL_API = os.environ.get("YANDEX_TRAVEL_API", "https://whitelabel.travel.yandex-net.ru")

# Бесплатные отслеживания и приглашения (app/referral.py)
FREE_TRACKINGS = _int("FREE_TRACKINGS", 3)      # каждому на старте
REFERRAL_BONUS = _int("REFERRAL_BONUS", 3)      # пригласившему — за друга, который поставил бронь на слежение
QUOTA_ENFORCED = _int("QUOTA_ENFORCED", 0)      # 0 — пока бесплатно: только считаем; 1 — без отслеживаний не следим
BOT_USERNAME = os.environ.get("BOT_USERNAME", "pricewatch_example_bot")  # для ссылок; бот сам обновляет при запуске
