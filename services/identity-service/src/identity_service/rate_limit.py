"""Redis-backed login rate limiter (per-username and per-client-IP)."""

from hashlib import sha256
from typing import Literal
from uuid import uuid4

from fastapi import HTTPException


# Keep expiring reservations separate from the existing failure counters so a
# successful login can reset username failures without deleting pending attempts.
RESERVE_SCRIPT = """
local window = tonumber(ARGV[3])
local now = tonumber(redis.call('TIME')[1])
local retry_after = 0
for i = 1, 2 do
    local pending = KEYS[i + 2]
    redis.call('ZREMRANGEBYSCORE', pending, '-inf', now)
    local failures = tonumber(redis.call('GET', KEYS[i]) or '0')
    local limit = tonumber(ARGV[i])
    if failures >= limit then
        local ttl = redis.call('TTL', KEYS[i])
        retry_after = math.max(retry_after, ttl == -1 and window or ttl, 1)
    elseif failures + redis.call('ZCARD', pending) >= limit then
        retry_after = math.max(retry_after, 1)
    end
end
if retry_after > 0 then
    return retry_after
end
for i = 3, 4 do
    redis.call('ZADD', KEYS[i], now + window, ARGV[4])
    redis.call('EXPIRE', KEYS[i], window)
end
return 0
"""

FINISH_SCRIPT = """
local now = tonumber(redis.call('TIME')[1])
for i = 1, 2 do
    local pending = KEYS[i + 2]
    local expires_at = redis.call('ZSCORE', pending, ARGV[1])
    redis.call('ZREM', pending, ARGV[1])
    if expires_at and tonumber(expires_at) > now then
        if ARGV[2] == 'failure' then
            local count = redis.call('INCR', KEYS[i])
            if count == 1 or redis.call('TTL', KEYS[i]) < 0 then
                redis.call('EXPIRE', KEYS[i], tonumber(ARGV[3]))
            end
        elseif ARGV[2] == 'success' and i == 2 then
            redis.call('DEL', KEYS[i])
        end
    end
end
"""

_UNAVAILABLE = "Dịch vụ xác thực tạm thời không khả dụng"
_TOO_MANY = "Quá nhiều lần đăng nhập thất bại. Vui lòng thử lại sau."


def _bucket(namespace: str, prefix: str, value: str) -> str:
    digest = sha256(value.encode("utf-8")).hexdigest()
    return f"identity:{namespace}:fail:{prefix}:{digest}"


class LoginRateLimiter:
    def __init__(
        self,
        cache,
        *,
        window_seconds: int = 900,
        max_per_user: int = 5,
        max_per_ip: int = 20,
        namespace: str = "login",
        too_many_message: str = _TOO_MANY,
        logger=None,
    ):
        self.cache = cache
        self.window_seconds = window_seconds
        self.max_per_user = max_per_user
        self.max_per_ip = max_per_ip
        self.namespace = namespace
        self.too_many_message = too_many_message
        self.logger = logger

    def _keys(self, ip: str, username: str) -> tuple[str, str, str, str]:
        ip_key = _bucket(self.namespace, "ip", ip.strip())
        user_key = _bucket(self.namespace, "user", username.strip().lower())
        return ip_key, user_key, f"{ip_key}:pending", f"{user_key}:pending"

    def reserve(self, ip: str, username: str) -> str:
        if self.cache is None:
            raise HTTPException(503, _UNAVAILABLE)
        keys = self._keys(ip, username)
        reservation = uuid4().hex
        try:
            retry_after = self.cache.eval(
                RESERVE_SCRIPT,
                len(keys),
                *keys,
                self.max_per_ip,
                self.max_per_user,
                self.window_seconds,
                reservation,
            )
        except Exception as exc:
            raise HTTPException(503, _UNAVAILABLE) from exc

        if retry_after > 0:
            raise HTTPException(
                429,
                self.too_many_message,
                headers={"Retry-After": str(retry_after)},
            )
        return reservation

    def finish(
        self,
        ip: str,
        username: str,
        reservation: str,
        *,
        outcome: Literal["success", "failure", "aborted"],
    ) -> None:
        keys = self._keys(ip, username)
        try:
            self.cache.eval(
                FINISH_SCRIPT, len(keys), *keys, reservation, outcome, self.window_seconds
            )
        except Exception as exc:
            if outcome == "failure":
                raise HTTPException(503, _UNAVAILABLE) from exc
            if self.logger is not None:
                self.logger.warning("Failed to release login rate limit reservation")
