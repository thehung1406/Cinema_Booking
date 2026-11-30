import os
from uuid import uuid4

from fastapi import HTTPException
import pytest
import redis as redis_module

from identity_service import tokens
from identity_service.rate_limit import LoginRateLimiter
from identity_support import FakeRedis


def test_rate_limiter_blocks_username_after_threshold_and_clears_on_success():
    cache = FakeRedis()
    limiter = LoginRateLimiter(cache, window_seconds=900, max_per_user=5, max_per_ip=20)

    for _ in range(5):
        limiter.check("203.0.113.10", "Alice")
        limiter.record_failure("203.0.113.10", "Alice")

    # Case/whitespace variants share the same username bucket.
    with pytest.raises(HTTPException) as blocked:
        limiter.check("203.0.113.11", "  alice  ")
    assert blocked.value.status_code == 429
    assert int(blocked.value.headers["Retry-After"]) > 0

    # Successful login clears username failures, but preserves IP failures.
    limiter.clear_user("Alice")
    limiter.check("203.0.113.10", "alice")
    assert len(cache.counts) == 1  # only the IP counter remains


def test_rate_limiter_blocks_ip_across_different_usernames():
    cache = FakeRedis()
    limiter = LoginRateLimiter(cache, window_seconds=900, max_per_user=5, max_per_ip=3)

    for i in range(3):
        limiter.check("203.0.113.20", f"user-{i}")
        limiter.record_failure("203.0.113.20", f"user-{i}")

    with pytest.raises(HTTPException) as blocked:
        limiter.check("203.0.113.20", "brand-new-user")
    assert blocked.value.status_code == 429
    assert int(blocked.value.headers["Retry-After"]) > 0

    # Another IP is unaffected.
    limiter.check("203.0.113.21", "brand-new-user")


def test_rate_limiter_fails_closed_when_redis_missing_or_unavailable():
    missing = LoginRateLimiter(None, window_seconds=900, max_per_user=5, max_per_ip=20)
    with pytest.raises(HTTPException) as err:
        missing.check("203.0.113.1", "alice")
    assert err.value.status_code == 503

    broken = LoginRateLimiter(FakeRedis(fail=True), window_seconds=900, max_per_user=5, max_per_ip=20)
    with pytest.raises(HTTPException) as err:
        broken.check("203.0.113.1", "alice")
    assert err.value.status_code == 503


def test_rate_limiter_lua_script_runs_against_real_redis():
    url = os.environ.get("IDENTITY_REDIS_URL", "")
    if not url:
        pytest.skip("IDENTITY_REDIS_URL not configured")
    client = redis_module.Redis.from_url(url, decode_responses=True, socket_timeout=3)
    try:
        user = f"redis-user-{uuid4().hex}"
        ip = f"203.0.113.{int(uuid4().hex[:2], 16) % 250 + 1}"
        limiter = LoginRateLimiter(client, window_seconds=60, max_per_user=2, max_per_ip=5)
        for _ in range(2):
            limiter.check(ip, user)
            limiter.record_failure(ip, user)
        with pytest.raises(HTTPException) as blocked:
            limiter.check(ip, user)
        assert blocked.value.status_code == 429
        assert 1 <= int(blocked.value.headers["Retry-After"]) <= 60
        limiter.clear_user(user)
        limiter.check(ip, user)
    finally:
        client.close()


def test_verify_password_always_executes_bcrypt_even_for_missing_oversized_or_corrupt_hash(monkeypatch):
    calls = []
    real_verify = tokens.passwords.verify

    def spy_verify(secret, hash_value):
        calls.append((secret, hash_value))
        return real_verify(secret, hash_value)

    monkeypatch.setattr(tokens.passwords, "verify", spy_verify)

    valid_hash = tokens.passwords.hash("Strong-test-password")
    assert tokens.verify_password("Strong-test-password", valid_hash) is True
    assert tokens.verify_password("wrong-password", valid_hash) is False
    assert tokens.verify_password("Strong-test-password", None) is False
    assert tokens.verify_password("a" * 80, valid_hash) is False
    assert tokens.verify_password("Strong-test-password", "not-a-valid-bcrypt-hash") is False

    # Every call executed bcrypt verification against either the user hash or DUMMY_PASSWORD_HASH.
    assert len(calls) >= 5
    dummy_calls = [h for _, h in calls if h == tokens.DUMMY_PASSWORD_HASH]
    assert len(dummy_calls) == 3
