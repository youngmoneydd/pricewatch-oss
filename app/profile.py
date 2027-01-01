"""Оформление бота в Telegram: имя, описание, меню команд, аватарка.

Выставляется само при запуске бота. Telegram строго ограничивает частоту этих вызовов,
поэтому повторно отправляем только то, что изменилось (отпечаток хранится в базе).
Поменять тексты — поправить их здесь и перезапустить бота.
"""
import hashlib
import json
import logging
from pathlib import Path

from . import config

log = logging.getLogger("profile")

AVATAR = Path(__file__).parent / "assets" / "avatar.jpg"

NAME = "Price Watch"


def description():
    """Текст на пустом экране чата, до первого сообщения. До 512 символов."""
    return (
        "Слежу за ценой забронированного отеля. Если тот же номер подешевеет, пришлю ссылку: "
        "перебронируете дешевле, а старую бронь отмените бесплатно.\n\n"
        "Чтобы начать, перешлите подтверждение брони."
    )


# В профиле бота и в превью ссылки на него. До 120 символов.
SHORT_DESCRIPTION = "Пишу, если забронированный отель подешевел, пока бронь можно бесплатно отменить."

# Меню команд. Описание — до 256 символов, но в меню видна только первая строка.
USER_COMMANDS = [
    ("list", "Мои брони"),
    ("invite", "Пригласить друга"),
    ("help", "Как пользоваться"),
]

ADMIN_COMMANDS = USER_COMMANDS + [
    ("edit", "Поправить бронь: /edit N"),
    ("stop", "Перестать следить: /stop N"),
    ("pending", "Что ждёт проверки"),
    ("all", "Все активные брони"),
    ("check", "Проверить сейчас: /check N"),
    ("price", "Ввести цену: /price N 21500"),
    ("soldout", "Номера нет в продаже: /soldout N"),
    ("probe", "Что видно на странице отеля: /probe N"),
    ("connector", "Сменить коннектор: /connector N имя"),
    ("connectors", "Список коннекторов"),
    ("stats", "Метрики теста"),
    ("admins", "Админы бота"),
]


def _commands(pairs):
    return [{"command": c, "description": d} for c, d in pairs]


def admin_ids(store=None):
    """Все админы: главные из .env и добавленные через бота."""
    return set(config.ADMIN_IDS) | (store.extra_admins() if store is not None else set())


def admin_menu(tg, chat_id, on=True):
    """Включить (или убрать) админское меню команд у одного человека. Не вышло — не страшно."""
    try:
        if on:
            tg.call("setMyCommands", commands=_commands(ADMIN_COMMANDS), scope={"type": "chat", "chat_id": chat_id})
        else:
            tg.call("deleteMyCommands", scope={"type": "chat", "chat_id": chat_id})
        return True
    except Exception as e:
        log.info("меню команд для %s не обновлено: %s", chat_id, e)
        return False


def _menu_button():
    if config.WEBAPP_URL:
        return {"type": "web_app", "text": "Мои брони", "web_app": {"url": config.WEBAPP_URL}}
    return {"type": "commands"}


def _steps(store=None):
    """(ключ, что отправляем, как отправить). Шаги независимы: ошибка одного не мешает остальным."""
    user_cmds, admin_cmds = _commands(USER_COMMANDS), _commands(ADMIN_COMMANDS)
    steps = [
        ("name", NAME, lambda tg: tg.call("setMyName", name=NAME)),
        ("description", description(), lambda tg: tg.call("setMyDescription", description=description())),
        ("short", SHORT_DESCRIPTION,
         lambda tg: tg.call("setMyShortDescription", short_description=SHORT_DESCRIPTION)),
        ("commands", user_cmds, lambda tg: tg.call("setMyCommands", commands=user_cmds)),
        # кнопка слева от поля ввода: открывает мини-приложение, если оно настроено (WEBAPP_URL), иначе — меню команд
        ("menu_button", _menu_button(), lambda tg: tg.call("setChatMenuButton", menu_button=_menu_button())),
    ]
    # Админам — расширенное меню. Сработает, только если админ уже писал боту; иначе повторим при следующем запуске.
    for a in sorted(admin_ids(store)):
        steps.append((f"admin_commands:{a}", admin_cmds, lambda tg, a=a: tg.call(
            "setMyCommands", commands=admin_cmds, scope={"type": "chat", "chat_id": a})))
    if AVATAR.exists():
        photo = AVATAR.read_bytes()
        steps.append(("avatar", photo, lambda tg: tg.upload(
            "setMyProfilePhoto", {"photo": {"type": "static", "photo": "attach://avatar"}},
            {"avatar": ("avatar.jpg", photo)})))
    return steps


def _fingerprint(payload):
    data = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False).encode()
    return hashlib.sha256(data).hexdigest()[:16]


def sync(tg, store):
    """Выставить оформление бота. Ошибки не роняют бота — только пишутся в лог."""
    for key, payload, step in _steps(store):
        fp = _fingerprint(payload)
        if store.kv_get(f"profile:{key}") == fp:
            continue
        try:
            step(tg)
            store.kv_set(f"profile:{key}", fp)
            log.info("Профиль бота: обновлено %s", key)
        except Exception as e:
            hint = " Аватарку можно поставить вручную: @BotFather → /setuserpic, файл app/assets/avatar.jpg." \
                if key == "avatar" else ""
            log.warning("Профиль бота: не удалось обновить %s: %s.%s", key, e, hint)


def report(tg, store=None):
    """Что Telegram сейчас показывает у бота — для проверки после деплоя: python -m app.profile"""
    me = tg.call("getMe")
    out = [f"Бот: @{me['username']}"]
    for title, method, key in (("Имя", "getMyName", "name"),
                               ("Коротко", "getMyShortDescription", "short_description"),
                               ("Описание", "getMyDescription", "description")):
        try:
            out.append(f"{title}: {tg.call(method).get(key) or '— пусто —'}")
        except Exception as e:
            out.append(f"{title}: ошибка {e}")
    try:
        cmds = tg.call("getMyCommands")
        out.append("Меню: " + (", ".join("/" + c["command"] for c in cmds) or "— пусто —"))
    except Exception as e:
        out.append(f"Меню: ошибка {e}")
    try:
        photos = tg.call("getUserProfilePhotos", user_id=me["id"], limit=1)
        out.append(f"Аватарок: {photos.get('total_count', 0)}")
    except Exception as e:
        out.append(f"Аватарка: ошибка {e}")
    if store is not None:
        done = {k: store.kv_get(f"profile:{k}") for k, _, _ in _steps(store)}
        out.append("Уже отправлено: " + (", ".join(k for k, v in done.items() if v) or "ничего"))
    return "\n".join(out)


if __name__ == "__main__":
    # Запускается внутри контейнера, где настройки уже в переменных окружения
    from .storage import Storage
    from .telegram import Telegram
    print(report(Telegram(config.BOT_TOKEN), Storage(config.DB_PATH)))
