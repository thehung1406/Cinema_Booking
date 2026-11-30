"""Redis-backed login rate limiter (per-username and per-client-IP)."""

from hashlib import sha256

from fastapi import HTTPException

INCR_EXPIRE_SCRIPT = """
local n = redis.call('INCR', KEYS[1])
if n == 1 or redis.call('TTL', KEYS[1]) < 0 then
    redis.call('EXPIRE', KEYS[1], tonumber(ARGV[1]))
end
return {n, redis.call('TTL', KEYS[1])}
"""

_UNAVAILABLE = "Dịch vụ xác thực tạm thời không khả dụng"
_TOO_MANY = "Quá nhiều lần đăng nhập thất bại. Vui lòng thử lại sau."


def _bucket(prefix: str, value: str) -> str:
    digest = sha256(value.encode("utf-8")).hexdigest()
    return f"identity:login:fail:{prefix}:{digest}"


class LoginRateLimiter:
    def __init__(
        self,
        cache,
        *,
        window_seconds: int = 900,
        max_per_user: int = 5,
        max_per_ip: int = 20,
        logger=None,
    ):
        self.cache = cache
        self.window_seconds = window_seconds
        self.max_per_user = max_per_user
        self.max_per_ip = max_per_ip
        self.logger = logger

    def _keys(self, ip: str, username: str) -> tuple[str, str]:
        return _bucket("ip", ip.strip()), _bucket("user", username.strip().lower())

    def _read_count_and_ttl(self, key: str) -> tuple[int, int]:
        raw = self.cache.get(key)
        if raw is None:
            return 0, 0
        count = int(raw)
        ttl = int(self.cache.ttl(key))
        return count, max(1, ttl if ttl > 0 else self.window_seconds)

    def check(self, ip: str, username: str) -> None:
        if self.cache is None:
            raise HTTPException(503, _UNAVAILABLE)
        ip_key, user_key = self._keys(ip, username)
        try:
            user_count, user_ttl = self._read_count_and_ttl(user_key)
            ip_count, ip_ttl = self._read_count_and_ttl(ip_key)
        except Exception as exc:
            raise HTTPException(503, _UNAVAILABLE) from exc

        retry_after = 0
        if user_count >= self.max_per_user:
            retry_after = max(retry_after, user_ttl)
        if ip_count >= self.max_per_ip:
            retry_after = max(retry_after, ip_ttl)
        if retry_after > 0:
            raise HTTPException(
                429,
                _TOO_MANY,
                headers={"Retry-After": str(retry_after)},
            )

    def record_failure(self, ip: str, username: str) -> None:
        if self.cache is None:
            raise HTTPException(503, _UNAVAILABLE)
        ip_key, user_key = self._keys(ip, username)
        try:
            self.cache.eval(INCR_EXPIRE_SCRIPT, 1, user_key, self.window_seconds)
            self.cache.eval(INCR_EXPIRE_SCRIPT, 1, ip_key, self.window_seconds)
        except Exception as exc:
            raise HTTPException(503, _UNAVAILABLE) from exc

    def clear_user(self, username: str) -> None:
        if self.cache is None:
            return
        user_key = _bucket("user", username.strip().lower())
        try:
            self.cache.delete(user_key)
        except Exception:
            if self.logger is not None:
                self.logger.warning("Failed to clear login rate limit bucket after login")
