from contextlib import contextmanager
from contextvars import ContextVar
from math import isfinite
from time import monotonic, time

from fastapi import HTTPException
from sqlalchemy import text


HEADER = "x-internal-cinema-price-deadline"
DEFAULT_SECONDS = 28
MAX_GATEWAY_SECONDS = 298
_deadline: ContextVar[float | None] = ContextVar("price_deadline", default=None)


class Expired(HTTPException):
    def __init__(self):
        super().__init__(503, "Hết thời gian cập nhật cấu hình bán vé")


def resolve(value: str | None) -> float:
    budget = DEFAULT_SECONDS
    if value is not None:
        try:
            until = float(value)
        except ValueError:
            until = float("nan")
        if isfinite(until):
            budget = min(MAX_GATEWAY_SECONDS, until - time())
    return monotonic() + budget


@contextmanager
def use(deadline: float):
    token = _deadline.set(deadline)
    try:
        yield
    finally:
        _deadline.reset(token)


def remaining() -> float | None:
    deadline = _deadline.get()
    if deadline is None:
        return None
    seconds = deadline - monotonic()
    if seconds <= 0:
        raise Expired()
    return seconds


def limit_lock_wait(db):
    seconds = remaining()
    if seconds is not None:
        db.execute(
            text("SELECT set_config('lock_timeout', :timeout, true)"),
            {"timeout": f"{max(1, int(seconds * 1000))}ms"},
        )
