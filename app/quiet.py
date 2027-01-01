"""«Тихий» режим для тестовых броней: пока идёт их проверка, админам ничего не уходит.

Тестировщики (их ID — в базе, команды /testers, /addtester, /deltester) пользуются ботом как обычные
клиенты, но их брони не попадают админам: ни «новая бронь», ни задания на ручную проверку,
ни подтверждения «подешевело» — уведомление о снижении цены сразу уходит самому тестировщику.
"""
import contextlib
import threading

_state = threading.local()


def active():
    return getattr(_state, "on", False)


@contextlib.contextmanager
def scope(on=True):
    prev = active()
    _state.on = bool(on)
    try:
        yield
    finally:
        _state.on = prev
