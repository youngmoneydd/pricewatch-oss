"""Запуск: python main.py  (настройки — в .env или переменных окружения)."""
import logging
import os
import signal
import threading
import time
from pathlib import Path


def load_env(path=".env"):
    p = Path(path)
    if not p.exists():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


load_env()

from app import config, profile, webapp  # noqa: E402
from app.bot import Bot  # noqa: E402
from app.connectors import build_registry  # noqa: E402
from app.storage import Storage  # noqa: E402
from app.telegram import Telegram  # noqa: E402
from app.tracker import Tracker  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger("main")


def tracker_loop(tracker):
    while True:
        try:
            tracker.run_due()
        except Exception:
            log.exception("tracker failed")
        time.sleep(300)  # каждые 5 минут смотрим, у каких броней подошло время проверки


def wait_for_telegram(tg):
    """Не падать, если Telegram недоступен: ждать и понятно писать в лог, в чём дело."""
    delay = 5
    while True:
        try:
            return tg.call("getMe", timeout=20)
        except RuntimeError:
            raise  # Telegram ответил отказом (например, неверный токен) — ждать бесполезно
        except Exception as e:
            how = f"через прокси {config.TELEGRAM_PROXY}" if config.TELEGRAM_PROXY else "напрямую"
            log.error("Нет связи с Telegram (%s): %s. Повтор через %s с. "
                      "Проверьте доступность Telegram из окружения", how, e, delay)
            time.sleep(delay)
            delay = min(delay * 2, 300)


def main():
    if not config.BOT_TOKEN:
        raise SystemExit("Нет BOT_TOKEN. Получите токен у @BotFather и пропишите в .env")
    store = Storage(config.DB_PATH)
    tg = Telegram(config.BOT_TOKEN)
    me = wait_for_telegram(tg)
    store.kv_set("bot_username", me["username"])  # для ссылок-приглашений
    log.info("Бот @%s запущен. Главные админы: %s, добавленные: %s", me["username"],
             config.ADMIN_IDS or "не заданы!", store.extra_admins() or "нет")
    profile.sync(tg, store)  # имя, описание, меню команд, аватарка — только то, что изменилось

    holder = {}
    registry = build_registry(lambda text: holder["bot"].notify_admins(text),
                              lambda name, data, caption=None: holder["bot"].notify_admins_file(name, data, caption),
                              store)
    tracker = Tracker(store, registry, tg)
    bot = holder["bot"] = Bot(store, tg, tracker, registry)

    threading.Thread(target=tracker_loop, args=(tracker,), daemon=True).start()
    try:
        webapp.serve(store)  # мини-приложение; наружу его выводит Caddy
    except OSError as e:
        log.error("Мини-приложение не запустилось: %s", e)

    # Остановка (docker stop, деплой): дорабатываем текущее сообщение и выходим, ничего не теряя
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *a: stop.set())

    offset = int(store.kv_get("offset", 0))
    while not stop.is_set():
        for upd in tg.updates(offset):
            t0 = time.time()
            bot.handle(upd)
            # отметку «обработано» ставим после обработки: если бота остановят посреди сообщения,
            # после запуска оно придёт снова, а не потеряется
            offset = upd["update_id"] + 1
            store.kv_set("offset", offset)
            took = time.time() - t0
            if took > 5:
                log.warning("сообщение %s обрабатывалось %.1f с", upd["update_id"], took)
            if stop.is_set():
                break
    log.info("Бот остановлен")


if __name__ == "__main__":
    main()
