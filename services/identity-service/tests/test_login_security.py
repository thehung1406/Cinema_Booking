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

    ip = "203.0.113.10"
    successful = limiter.reserve(ip, "Alice")
    for _ in range(4):
        attempt = limiter.reserve(ip, "Alice")
        limiter.finish(ip, "Alice", attempt, outcome="failure")

    # Case/whitespace variants share the same username bucket.
    with pytest.raises(HTTPException) as blocked:
        limiter.reserve("203.0.113.11", "  alice  ")
    assert blocked.value.status_code == 429
    assert int(blocked.value.headers["Retry-After"]) > 0

    # Successful login clears username failures, but preserves IP failures.
    limiter.finish(ip, "Alice", successful, outcome="success")
    limiter.reserve(ip, "alice")
    assert list(cache.counts.values()) == [4]  # only the IP failures remain


def test_rate_limiter_blocks_ip_across_different_usernames():
    cache = FakeRedis()
    limiter = LoginRateLimiter(cache, window_seconds=900, max_per_user=5, max_per_ip=3)

    for i in range(3):
        username = f"user-{i}"
        attempt = limiter.reserve("203.0.113.20", username)
        limiter.finish("203.0.113.20", username, attempt, outcome="failure")

    with pytest.raises(HTTPException) as blocked:
        limiter.reserve("203.0.113.20", "brand-new-user")
    assert blocked.value.status_code == 429
    assert int(blocked.value.headers["Retry-After"]) > 0

    # Another IP is unaffected.
    limiter.reserve("203.0.113.21", "brand-new-user")


def test_rate_limiter_fails_closed_when_redis_missing_or_unavailable():
    missing = LoginRateLimiter(None, window_seconds=900, max_per_user=5, max_per_ip=20)
    with pytest.raises(HTTPException) as err:
        missing.reserve("203.0.113.1", "alice")
    assert err.value.status_code == 503

    broken = LoginRateLimiter(FakeRedis(fail=True), window_seconds=900, max_per_user=5, max_per_ip=20)
    with pytest.raises(HTTPException) as err:
        broken.reserve("203.0.113.1", "alice")
    assert err.value.status_code == 503


def test_rate_limiter_reserves_and_settles_attempts_against_real_redis():
    url = os.environ.get("IDENTITY_REDIS_URL", "")
    if not url:
        pytest.skip("IDENTITY_REDIS_URL not configured")
    client = redis_module.Redis.from_url(url, decode_responses=True, socket_timeout=3)
    try:
        user = f"redis-user-{uuid4().hex}"
        other_user = f"{user}-other"
        ip = f"2001:db8::{uuid4().hex[:4]}:{uuid4().hex[:4]}"
        other_ip = f"2001:db8:1::{uuid4().hex[:4]}:{uuid4().hex[:4]}"
        limiter = LoginRateLimiter(client, window_seconds=60, max_per_user=2, max_per_ip=2)
        successful = limiter.reserve(ip, user)
        pending = limiter.reserve(ip, user)
        with pytest.raises(HTTPException) as blocked:
            limiter.reserve(other_ip, user)
        assert blocked.value.status_code == 429
        assert 1 <= int(blocked.value.headers["Retry-After"]) <= 60
        with pytest.raises(HTTPException) as blocked:
            limiter.reserve(ip, other_user)
        assert blocked.value.status_code == 429

        limiter.finish(ip, user, successful, outcome="success")
        failed = limiter.reserve(ip, user)
        limiter.finish(ip, user, failed, outcome="failure")
        with pytest.raises(HTTPException) as blocked:
            limiter.reserve(ip, user)
        assert blocked.value.status_code == 429

        limiter.finish(ip, user, pending, outcome="aborted")
        last = limiter.reserve(ip, user)
        limiter.finish(ip, user, last, outcome="aborted")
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


def test_rate_limiter_namespaces_isolate_ip_and_user_buckets():
    cache = FakeRedis()
    login_limiter = LoginRateLimiter(cache, window_seconds=900, max_per_user=2, max_per_ip=3, namespace="login")
    pw_limiter = LoginRateLimiter(
        cache,
        window_seconds=900,
        max_per_user=2,
        max_per_ip=3,
        namespace="password-change",
        too_many_message="pw-limit",
    )

    for i in range(3):
        username = "1" if i == 0 else f"other-{i}"
        attempt = login_limiter.reserve("203.0.113.10", username)
        login_limiter.finish("203.0.113.10", username, attempt, outcome="failure")

    with pytest.raises(HTTPException) as blocked:
        login_limiter.reserve("203.0.113.10", "brand-new")
    assert blocked.value.status_code == 429

    # Login failures do not block the password-change namespace for the same IP or key.
    pw_attempt = pw_limiter.reserve("203.0.113.10", "1")
    pw_limiter.finish("203.0.113.10", "1", pw_attempt, outcome="failure")
    pw_attempt2 = pw_limiter.reserve("203.0.113.11", "1")
    pw_limiter.finish("203.0.113.11", "1", pw_attempt2, outcome="failure")
    with pytest.raises(HTTPException) as pw_blocked:
        pw_limiter.reserve("203.0.113.12", "1")
    assert pw_blocked.value.status_code == 429
    assert pw_blocked.value.detail == "pw-limit"
