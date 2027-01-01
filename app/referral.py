"""Бесплатные отслеживания и приглашения друзей.

- Каждому — FREE_TRACKINGS бесплатных отслеживаний (одно отслеживание — одна бронь, поставленная
  на слежение кнопкой «Следить за ценой»; удаление брони отслеживание не возвращает).
- Личная ссылка t.me/<бот>?start=ref<ID>. Кто пришёл по ней и поставил на слежение первую бронь —
  пригласившему +REFERRAL_BONUS отслеживаний (один раз за каждого друга).
- Пока сервис бесплатный: QUOTA_ENFORCED=0 — счётчик ведётся и показывается, но слежение не запрещается.
  QUOTA_ENFORCED=1 — когда отслеживания кончились, бот предлагает пригласить друга.
- Админы и тестировщики — без ограничений.
"""
from urllib.parse import quote

from . import config

REF_PREFIX = "ref"


def bot_username(store):
    return store.kv_get("bot_username") or config.BOT_USERNAME


def invite_link(store, chat_id):
    return f"https://t.me/{bot_username(store)}?start={REF_PREFIX}{chat_id}"


def share_link(store, chat_id):
    """Ссылка «поделиться» в Telegram: откроет выбор чата с готовым текстом приглашения."""
    text = ("Price Watch следит за ценой забронированного отеля и пишет, если тот же номер подешевел, "
            "пока бронь можно отменить бесплатно. Первые 3 отслеживания бесплатно.")
    return f"https://t.me/share/url?url={quote(invite_link(store, chat_id), safe='')}&text={quote(text, safe='')}"


def parse_ref(arg):
    """«ref123456» → 123456; иначе None."""
    if arg and arg.startswith(REF_PREFIX) and arg[len(REF_PREFIX):].isdigit():
        return int(arg[len(REF_PREFIX):])
    return None


def unlimited(store, chat_id):
    from . import profile
    return chat_id in profile.admin_ids(store) or store.is_tester(chat_id)


def quota(store, chat_id):
    """{"total", "used", "left", "unlimited"}"""
    u = store.user(chat_id)
    total = config.FREE_TRACKINGS + (u["bonus"] if u else 0)
    used = u["used"] if u else 0
    return {"total": total, "used": used, "left": max(0, total - used), "unlimited": unlimited(store, chat_id)}


def can_start(store, chat_id):
    q = quota(store, chat_id)
    return q["unlimited"] or q["left"] > 0 or not config.QUOTA_ENFORCED


def register(store, chat_id, ref_arg):
    """Человек открыл бота по ссылке-приглашению. Записываем пригласившего, только если человек новый
    (не пользовался ботом) и пригласил не сам себя. Возвращает ID пригласившего или None."""
    ref = parse_ref(ref_arg)
    if not ref or ref == chat_id:
        return None
    if store.user(chat_id) or store.user_bookings(chat_id, only_active=False):
        return None
    store.ensure_user(chat_id, referrer=ref)
    return ref


def tracking_started(store, chat_id):
    """Бронь поставлена на слежение. Тратит одно отслеживание; если это первая бронь приглашённого —
    начисляет бонус пригласившему и возвращает его ID (чтобы бот его обрадовал)."""
    store.ensure_user(chat_id)
    store.add_used(chat_id)
    u = store.user(chat_id)
    if u["referrer"] and not u["rewarded"]:
        store.mark_rewarded(chat_id)
        store.ensure_user(u["referrer"])
        store.add_bonus(u["referrer"], config.REFERRAL_BONUS)
        return u["referrer"]
    return None


def left_text(q):
    if q["unlimited"]:
        return ""
    return f"Бесплатных отслеживаний осталось: {q['left']} из {q['total']}."
