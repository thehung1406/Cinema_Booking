from datetime import timedelta
from uuid import uuid4
import pytest
from fastapi.testclient import TestClient
from jose import jwt
from sqlalchemy import select, text
from sqlalchemy.orm import Session
from identity_service.config import Settings
from identity_service.main import create_app
from identity_service.models import User, LoginSession, utcnow
from identity_service.tokens import digest, mint
from identity_support import FakeRedis, register, login, login_with_cookie, bearer


def test_register_login_public_payload_cannot_choose_role_or_leak_hash(identity_client, identity_store):
    user = register(identity_client)
    assert user["role"] == "USER" and "password" not in user
    bad = dict(username="escalate", password="Strong-test-password", email="bad@example.com",
               full_name="Bad", role_id=2, is_active=True)
    assert identity_client.post("/auth/register", json=bad).status_code == 422
    assert identity_client.post("/auth/register", json={**bad, "role_id": None}).status_code == 422
    pair, refresh_token, login_resp = login_with_cookie(identity_client)
    assert "refresh_token" not in pair
    assert "httponly" in login_resp.headers["set-cookie"].lower()
    assert identity_client.get("/auth/me", headers=bearer(pair)).json()["id"] == user["id"]
    assert identity_client.get("/admin/employees", headers=bearer(pair)).status_code == 403
    with Session(identity_store) as db:
        row = db.get(User, user["id"])
        assert row.password != "Strong-test-password"
        session = db.scalar(select(LoginSession))
        assert session.refresh_digest != refresh_token
        assert session.refresh_digest == digest(refresh_token)


def test_logout_revokes_access_and_refresh_immediately(identity_client, identity_settings):
    register(identity_client)
    pair, rt1, _ = login_with_cookie(identity_client)
    refreshed = identity_client.post("/auth/refresh", cookies={"refresh_token": rt1})
    assert refreshed.status_code == 200
    assert "refresh_token" not in refreshed.json()
    other_access = refreshed.json()["access_token"]
    rt2 = refreshed.cookies["refresh_token"]
    assert rt2 != rt1
    logout_resp = identity_client.post("/auth/logout", headers=bearer(pair))
    assert logout_resp.status_code == 200
    assert "max-age=0" in logout_resp.headers["set-cookie"].lower()
    assert identity_client.get("/auth/me", headers=bearer(pair)).status_code == 401
    assert identity_client.get("/auth/me", headers={"Authorization": "Bearer " + other_access}).status_code == 401
    assert identity_client.post("/auth/refresh", cookies={"refresh_token": rt1}).status_code == 401
    assert identity_client.post("/auth/refresh", cookies={"refresh_token": rt2}).status_code == 401


def test_refresh_rotation_and_reuse_revokes_entire_session(identity_client, identity_store):
    import os
    register(identity_client)
    s1_pair, rt1, _ = login_with_cookie(identity_client)
    s2_pair, s2_rt, _ = login_with_cookie(identity_client)
    s1_sid = jwt.get_unverified_claims(rt1)["sid"]
    with Session(identity_store) as db:
        original_expiry = db.get(LoginSession, s1_sid).expires_at

    r1 = identity_client.post("/auth/refresh", cookies={"refresh_token": rt1})
    assert r1.status_code == 200
    assert "refresh_token" not in r1.json()
    rt2 = r1.cookies["refresh_token"]
    assert rt2 != rt1
    with Session(identity_store) as db:
        row = db.get(LoginSession, s1_sid)
        assert row.refresh_digest == digest(rt2)
        assert row.expires_at == original_expiry
        assert row.revoked_at is None

    r2 = identity_client.post("/auth/refresh", cookies={"refresh_token": rt2})
    assert r2.status_code == 200
    rt3 = r2.cookies["refresh_token"]
    access3 = r2.json()["access_token"]
    assert rt3 not in {rt1, rt2}
    assert identity_client.get("/auth/me", headers={"Authorization": "Bearer " + access3}).status_code == 200

    # Replaying an already-rotated refresh token must fail, clear cookie, and revoke the whole session.
    reused = identity_client.post("/auth/refresh", cookies={"refresh_token": rt1})
    assert reused.status_code == 401
    assert "max-age=0" in reused.headers["set-cookie"].lower()
    with Session(identity_store) as db:
        assert db.get(LoginSession, s1_sid).revoked_at is not None

    # Latest refresh token and all access tokens of the compromised session are now invalid.
    assert identity_client.post("/auth/refresh", cookies={"refresh_token": rt3}).status_code == 401
    assert identity_client.get("/auth/me", headers=bearer(s1_pair)).status_code == 401
    assert identity_client.get("/auth/me", headers={"Authorization": "Bearer " + access3}).status_code == 401
    private = {"X-Service-Key": os.environ["BOOKING_SERVICE_KEY"]}
    assert identity_client.post("/internal/v1/auth/introspect", headers=private, json={"token": access3}).status_code == 401

    # Independent session of the same user remains active.
    assert identity_client.get("/auth/me", headers=bearer(s2_pair)).status_code == 200
    assert identity_client.post("/auth/refresh", cookies={"refresh_token": s2_rt}).status_code == 200


def test_refresh_cookie_defaults_and_missing_or_oversized_cookie(identity_client, identity_store):
    register(identity_client)
    # Missing or oversized cookie is rejected cleanly without touching sessions.
    identity_client.cookies.clear()
    assert identity_client.post("/auth/refresh").status_code == 401
    oversized = identity_client.post("/auth/refresh", cookies={"refresh_token": "x" * 8193})
    assert oversized.status_code == 401
    assert "max-age=0" in oversized.headers["set-cookie"].lower()

    # Production defaults enforce HttpOnly, Secure, SameSite=lax and Path=/api/auth.
    prod_settings = Settings(
        writes_enabled=True,
        current_kid="test-key",
        signing_keys={"test-key": "isolated-signing-key-32-characters-test-only"},
    )
    with TestClient(create_app(prod_settings, engine=identity_store, cache=FakeRedis()), base_url="https://testserver") as secure_client:
        login_resp = secure_client.post("/auth/login", data={"username": "customer", "password": "Strong-test-password"})
        assert login_resp.status_code == 200
        cookie_header = login_resp.headers["set-cookie"].lower()
        assert "refresh_token=" in cookie_header
        assert "httponly" in cookie_header
        assert "secure" in cookie_header
        assert "samesite=lax" in cookie_header
        assert "path=/api/auth" in cookie_header
        assert "max-age=" in cookie_header


def test_dynamic_grants_role_lock_and_unlock_do_not_trust_old_claims(identity_client, identity_settings):
    import os
    user = register(identity_client)
    pair = login(identity_client)
    admin = bearer(login(identity_client, "admin"))
    private = {"X-Service-Key": os.environ["BOOKING_SERVICE_KEY"]}
    def introspect():
        return identity_client.post("/internal/v1/auth/introspect", headers=private, json={"token": pair["access_token"]})
    assert introspect().json()["permissions"] == []
    assert identity_client.put(f'/access-control/users/{user["id"]}/role', headers=admin, json={"role_id": 3}).status_code == 200
    assert introspect().json()["role"] == "STAFF"
    assert identity_client.put('/access-control/roles/3/permissions', headers=admin, json={"permission_ids": [3, 4]}).status_code == 200
    assert introspect().json()["permissions"] == ["reviews.moderate", "tickets.check_in"]
    assert identity_client.put('/access-control/roles/3/permissions', headers=admin, json={"permission_ids": []}).status_code == 200
    assert introspect().json()["permissions"] == []
    assert identity_client.put(f'/admin/employees/{user["id"]}/status', headers=admin, json={"is_active": False}).status_code == 200
    assert introspect().status_code == 401  # session was also revoked
    assert identity_client.post('/auth/login', data={"username": "customer", "password": "Strong-test-password"}).status_code == 401
    assert identity_client.put(f'/admin/employees/{user["id"]}/status', headers=admin, json={"is_active": True}).status_code == 200
    assert introspect().status_code == 401
    login(identity_client)
    assert identity_client.put('/access-control/roles/2/permissions', headers=admin, json={"permission_ids": []}).status_code == 409
    assert identity_client.put('/access-control/users/1/role', headers=admin, json={"role_id": 1}).status_code == 409
    assert identity_client.put('/admin/employees/1/status', headers=admin, json={"is_active": False}).status_code == 409


def test_review_only_staff_can_open_dashboard_without_other_admin_access(identity_client):
    user = register(identity_client)
    pair = login(identity_client)
    admin = bearer(login(identity_client, 'admin'))
    identity_client.put(f'/access-control/users/{user["id"]}/role', headers=admin, json={'role_id': 3})
    identity_client.put('/access-control/roles/3/permissions', headers=admin, json={'permission_ids': [3]})
    response = identity_client.get('/admin/session', headers=bearer(pair))
    assert response.status_code == 200
    assert response.json()['permissions'] == ['reviews.moderate']
    assert identity_client.get('/admin/employees', headers=bearer(pair)).status_code == 403


def test_reconciliation_grant_updates_admin_session_and_payment_introspection(identity_client):
    import os

    user = register(identity_client)
    pair = login(identity_client)
    operator = bearer(pair)
    admin = bearer(login(identity_client, "admin"))
    private = {"X-Service-Key": os.environ["PAYMENT_SERVICE_KEY"]}
    role_permissions = "/access-control/roles/3/permissions"
    catalog = identity_client.get("/access-control/permissions", headers=admin)
    assert catalog.status_code == 200
    permission_id = next(
        permission["id"]
        for permission in catalog.json()
        if permission["code"] == "payments.reconcile"
    )

    def introspect():
        response = identity_client.post(
            "/internal/v1/auth/introspect",
            headers=private,
            json={"token": pair["access_token"]},
        )
        assert response.status_code == 200
        return response.json()["permissions"]

    assert identity_client.put(
        f'/access-control/users/{user["id"]}/role', headers=admin, json={"role_id": 3}
    ).status_code == 200
    assert introspect() == []
    assert identity_client.get("/admin/session", headers=operator).status_code == 403

    assert identity_client.put(
        role_permissions, headers=admin, json={"permission_ids": [permission_id]}
    ).status_code == 200
    assert introspect() == ["payments.reconcile"]
    session = identity_client.get("/admin/session", headers=operator)
    assert session.status_code == 200
    assert session.json()["permissions"] == ["payments.reconcile"]
    assert identity_client.get("/admin/employees", headers=operator).status_code == 403

    assert identity_client.put(
        role_permissions, headers=admin, json={"permission_ids": []}
    ).status_code == 200
    assert introspect() == []
    assert identity_client.get("/admin/session", headers=operator).status_code == 403


@pytest.mark.parametrize("mutation", ["expired", "wrong-key", "wrong-issuer", "wrong-audience", "wrong-type", "no-session", "forged-role", "no-exp", "no-kid", "none-alg"])
def test_invalid_tokens_and_role_escalation(identity_client, identity_settings, mutation):
    user = register(identity_client)
    pair, refresh_token, _ = login_with_cookie(identity_client)
    token = pair["access_token"]
    claims = jwt.get_unverified_claims(token)
    key = identity_settings.signing_keys[identity_settings.current_kid]
    headers = {"kid": identity_settings.current_kid}
    algorithm = "HS256"
    if mutation == "expired": claims["exp"] = int((utcnow()-timedelta(minutes=1)).timestamp())
    if mutation == "wrong-key": key = "forged-key-32-characters-for-tests-only"
    if mutation == "wrong-issuer": claims["iss"] = "attacker"
    if mutation == "wrong-audience": claims["aud"] = "different-api"
    if mutation == "wrong-type": token = refresh_token
    if mutation == "no-session": claims["sid"] = str(uuid4())
    if mutation == "forged-role": claims["role"] = "ADMIN"
    if mutation == "no-exp": claims.pop("exp")
    if mutation == "no-kid": headers = {}
    if mutation == "none-alg":
        import base64, json
        enc = lambda data: base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()
        token = enc({"alg": "none", "kid": identity_settings.current_kid}) + "." + enc(claims) + "."
    elif mutation != "wrong-type":
        token = jwt.encode(claims, key, algorithm=algorithm, headers=headers)
    response = identity_client.get("/auth/me", headers={"Authorization": "Bearer " + token})
    if mutation == "forged-role":
        assert response.status_code == 200 and response.json()["role"] == "USER"
        assert identity_client.get("/admin/session", headers={"Authorization": "Bearer " + token}).status_code == 403
    else:
        assert response.status_code == 401


def test_key_rotation_overlap_then_retirement(identity_client, identity_settings):
    register(identity_client)
    old, old_refresh, _ = login_with_cookie(identity_client)
    identity_settings.signing_keys["next-key"] = "next-isolated-signing-key-at-least-32-bytes"
    identity_settings.current_kid = "next-key"
    new = login(identity_client)
    assert jwt.get_unverified_header(new["access_token"])["kid"] == "next-key"
    assert identity_client.get("/auth/me", headers=bearer(old)).status_code == 200
    del identity_settings.signing_keys["test-key"]
    assert identity_client.get("/auth/me", headers=bearer(old)).status_code == 401
    assert identity_client.post("/auth/refresh", cookies={"refresh_token": old_refresh}).status_code == 401
    assert identity_client.get("/auth/me", headers=bearer(new)).status_code == 200


def test_private_credentials_profile_allowlist_and_freeze(identity_client, identity_settings):
    import os
    user = register(identity_client)
    pair, refresh_token, _ = login_with_cookie(identity_client)
    ai_headers = {"X-Service-Key": os.environ["AI_SERVICE_KEY"]}
    booking_headers = {"X-Service-Key": os.environ["BOOKING_SERVICE_KEY"]}
    review_headers = {"X-Service-Key": os.environ["REVIEW_SERVICE_KEY"]}
    operator_headers = {"X-Service-Key": os.environ["OPERATOR_SERVICE_KEY"]}
    path = "/internal/v1/auth/introspect"
    assert identity_client.post(path, json={"token": pair["access_token"]}).status_code == 401
    # AI key can introspect tokens, but is forbidden from reading user profiles or legacy auth context.
    response = identity_client.post(path, headers=ai_headers, json={"token": pair["access_token"]})
    assert response.status_code == 200
    assert set(response.json()) == {"user_id", "role", "permissions", "is_active"}
    assert identity_client.post("/internal/v1/users/profiles", headers=ai_headers, json={"user_ids": [user["id"]]}).status_code == 403
    assert identity_client.post("/internal/v1/auth/context", headers=ai_headers, json={"token": pair["access_token"]}).status_code == 403
    assert identity_client.post("/internal/v1/auth/context", headers=operator_headers, json={"token": pair["access_token"]}).status_code == 200
    for allowed_headers in (booking_headers, review_headers):
        profiles = identity_client.post("/internal/v1/users/profiles", headers=allowed_headers, json={"user_ids": [user["id"]]}).json()
        assert set(profiles[0]) == {"id", "username", "email", "full_name", "phone", "role", "avatar"}
    identity_settings.writes_enabled = False
    assert identity_client.post("/auth/logout", headers=bearer(pair)).status_code == 503
    assert identity_client.post("/auth/refresh", cookies={"refresh_token": refresh_token}).status_code == 503
    assert identity_client.get("/auth/me", headers=bearer(pair)).status_code == 200


def test_session_deadline_and_legacy_jwt_rejected(identity_client, identity_store, identity_settings):
    register(identity_client)
    pair = login(identity_client)
    with Session(identity_store) as db:
        session = db.scalar(select(LoginSession))
        session.expires_at = utcnow()-timedelta(seconds=1)
        db.commit()
    assert identity_client.get("/auth/me", headers=bearer(pair)).status_code == 401
    legacy = jwt.encode(dict(sub="1", type="access", exp=utcnow()+timedelta(minutes=15)),
        identity_settings.signing_keys["test-key"], algorithm="HS256")
    assert identity_client.get("/auth/me", headers={"Authorization": "Bearer " + legacy}).status_code == 401


def test_login_rate_limits_by_username_and_ip_and_fails_closed_on_redis_error(identity_client, identity_cache):
    register(identity_client)

    for _ in range(5):
        resp = identity_client.post(
            "/auth/login",
            data={"username": "customer", "password": "wrong-password"},
            headers={"X-Real-IP": "203.0.113.10"},
        )
        assert resp.status_code == 401

    blocked = identity_client.post(
        "/auth/login",
        data={"username": "customer", "password": "Strong-test-password"},
        headers={"X-Real-IP": "203.0.113.11"},
    )
    assert blocked.status_code == 429
    assert int(blocked.headers["retry-after"]) > 0

    # Independent IP quota across unknown usernames hits 429 on attempt 21.
    for i in range(20):
        resp = identity_client.post(
            "/auth/login",
            data={"username": f"nobody-{i}", "password": "wrong-password"},
            headers={"X-Real-IP": "203.0.113.50"},
        )
        assert resp.status_code == 401
    ip_blocked = identity_client.post(
        "/auth/login",
        data={"username": "admin", "password": "Strong-test-password"},
        headers={"X-Real-IP": "203.0.113.50"},
    )
    assert ip_blocked.status_code == 429
    # Another IP can still log in as admin.
    ok = identity_client.post(
        "/auth/login",
        data={"username": "admin", "password": "Strong-test-password"},
        headers={"X-Real-IP": "203.0.113.51"},
    )
    assert ok.status_code == 200

    # Redis outage fails closed on /auth/login and /health/ready, while /auth/me still works.
    identity_cache.fail = True
    assert identity_client.get("/health/ready").status_code == 503
    assert identity_client.post(
        "/auth/login",
        data={"username": "admin", "password": "Strong-test-password"},
        headers={"X-Real-IP": "203.0.113.52"},
    ).status_code == 503
    assert identity_client.get("/auth/me", headers=bearer(ok.json())).status_code == 200
    identity_cache.fail = False


def test_login_runs_dummy_bcrypt_and_defers_for_update_lock_until_after_verify(
    identity_client, identity_store, monkeypatch
):
    from sqlalchemy import event
    from identity_service import tokens

    user = register(identity_client)
    admin = bearer(login(identity_client, "admin"))

    verify_calls = []
    real_verify = tokens.passwords.verify

    def spy_verify(secret, hash_value):
        verify_calls.append(hash_value)
        return real_verify(secret, hash_value)

    monkeypatch.setattr(tokens.passwords, "verify", spy_verify)

    # Unknown user and oversized password both execute dummy bcrypt.
    assert identity_client.post(
        "/auth/login",
        data={"username": "missing-user", "password": "wrong-password"},
        headers={"X-Real-IP": "203.0.113.60"},
    ).status_code == 401
    assert identity_client.post(
        "/auth/login",
        data={"username": "customer", "password": "x" * 80},
        headers={"X-Real-IP": "203.0.113.61"},
    ).status_code == 401
    assert verify_calls == [tokens.DUMMY_PASSWORD_HASH, tokens.DUMMY_PASSWORD_HASH]

    # Track SQL statements around bcrypt verification on a valid login.
    statements_before_verify = []
    statements_after_verify = []
    seen_verify = False

    def before_cursor_execute(conn, cursor, statement, parameters, context, executemany):
        if "FROM users" in statement:
            (statements_after_verify if seen_verify else statements_before_verify).append(statement)

    def lock_checked_verify(secret, hash_value):
        nonlocal seen_verify
        seen_verify = True
        return real_verify(secret, hash_value)

    event.listen(identity_store, "before_cursor_execute", before_cursor_execute)
    monkeypatch.setattr(tokens.passwords, "verify", lock_checked_verify)
    try:
        resp = identity_client.post(
            "/auth/login",
            data={"username": "customer", "password": "Strong-test-password"},
            headers={"X-Real-IP": "203.0.113.62"},
        )
        assert resp.status_code == 200
    finally:
        event.remove(identity_store, "before_cursor_execute", before_cursor_execute)

    assert statements_before_verify and all("FOR UPDATE" not in s for s in statements_before_verify)
    assert any("FOR UPDATE" in s for s in statements_after_verify)

    # TOCTOU: if account is locked while bcrypt runs, deferred lock re-checks is_active and rejects login.
    def lock_account_during_verify(secret, hash_value):
        result = real_verify(secret, hash_value)
        with Session(identity_store) as side_db:
            row = side_db.get(User, user["id"])
            row.is_active = False
            side_db.commit()
        return result

    monkeypatch.setattr(tokens.passwords, "verify", lock_account_during_verify)
    raced = identity_client.post(
        "/auth/login",
        data={"username": "customer", "password": "Strong-test-password"},
        headers={"X-Real-IP": "203.0.113.63"},
    )
    assert raced.status_code == 401
    # Locked account still executes dummy bcrypt on subsequent login attempts.
    verify_calls.clear()
    monkeypatch.setattr(tokens.passwords, "verify", spy_verify)
    assert identity_client.post(
        "/auth/login",
        data={"username": "customer", "password": "Strong-test-password"},
        headers={"X-Real-IP": "203.0.113.64"},
    ).status_code == 401
    assert verify_calls == [tokens.DUMMY_PASSWORD_HASH]
    assert identity_client.put(
        f'/admin/employees/{user["id"]}/status', headers=admin, json={"is_active": True}
    ).status_code == 200


def test_users_manage_only_cannot_modify_or_lock_privileged_accounts(identity_client):
    admin = bearer(login(identity_client, "admin"))
    hr_manager = register(identity_client, "hr_manager")
    peer_manager = register(identity_client, "peer_manager")
    regular_user = register(identity_client, "regular_user")

    # Role 3 (STAFF) gets ONLY users.manage (permission id 1), NOT roles.manage (id 2).
    assert identity_client.put(
        "/access-control/roles/3/permissions", headers=admin, json={"permission_ids": [1]}
    ).status_code == 200
    assert identity_client.put(
        f'/access-control/users/{hr_manager["id"]}/role', headers=admin, json={"role_id": 3}
    ).status_code == 200
    assert identity_client.put(
        f'/access-control/users/{peer_manager["id"]}/role', headers=admin, json={"role_id": 3}
    ).status_code == 200

    hr_headers = bearer(login(identity_client, "hr_manager"))

    # Can edit and lock a non-privileged account.
    assert identity_client.put(
        f'/admin/employees/{regular_user["id"]}',
        headers=hr_headers,
        json={"email": "regular.updated@example.com", "full_name": "Updated", "phone": None},
    ).status_code == 200
    assert identity_client.put(
        f'/admin/employees/{regular_user["id"]}/status',
        headers=hr_headers,
        json={"is_active": False},
    ).status_code == 200

    # Cannot edit or lock ADMIN (has roles.manage & users.manage).
    assert identity_client.put(
        "/admin/employees/1",
        headers=hr_headers,
        json={"email": "hijack@example.com", "full_name": "Hijacked", "phone": None},
    ).status_code == 403
    assert identity_client.put(
        "/admin/employees/1/status",
        headers=hr_headers,
        json={"is_active": False},
    ).status_code == 403

    # Cannot edit or lock another employee who has users.manage.
    assert identity_client.put(
        f'/admin/employees/{peer_manager["id"]}',
        headers=hr_headers,
        json={"email": "peer.hijack@example.com", "full_name": "Peer", "phone": None},
    ).status_code == 403
    assert identity_client.put(
        f'/admin/employees/{peer_manager["id"]}/status',
        headers=hr_headers,
        json={"is_active": False},
    ).status_code == 403

    # Self-lock still returns 409.
    assert identity_client.put(
        f'/admin/employees/{hr_manager["id"]}/status',
        headers=hr_headers,
        json={"is_active": False},
    ).status_code == 409

    # Admin with roles.manage can still edit and lock hr_manager.
    assert identity_client.put(
        f'/admin/employees/{hr_manager["id"]}',
        headers=admin,
        json={"email": "hr.updated@example.com", "full_name": "HR", "phone": None},
    ).status_code == 200
    assert identity_client.put(
        f'/admin/employees/{hr_manager["id"]}/status',
        headers=admin,
        json={"is_active": False},
    ).status_code == 200


def test_customer_profile_update_allows_only_profile_fields_and_guards_email_uniqueness(
    identity_client, identity_settings
):
    user = register(identity_client)
    other = register(identity_client, "other_customer")
    auth = bearer(login(identity_client))

    assert (
        identity_client.put(
            "/user/profile",
            json={"full_name": "Anon", "email": "anon@example.com", "phone": None},
        ).status_code
        == 401
    )

    updated = identity_client.put(
        "/user/profile",
        headers=auth,
        json={"full_name": "  Khách Hàng Mới  ", "email": "customer.new@example.com", "phone": ""},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json() == {
        "id": user["id"],
        "username": "customer",
        "email": "customer.new@example.com",
        "full_name": "Khách Hàng Mới",
        "phone": None,
        "role": "USER",
    }

    # Keeping the same email and updating phone succeeds.
    keep_email = identity_client.put(
        "/user/profile",
        headers=auth,
        json={"full_name": "Khách Hàng Mới", "email": "customer.new@example.com", "phone": "0901234567"},
    )
    assert keep_email.status_code == 200
    assert keep_email.json()["phone"] == "0901234567"

    # Cannot take another user's email.
    duplicate = identity_client.put(
        "/user/profile",
        headers=auth,
        json={"full_name": "Khách Hàng Mới", "email": other["email"], "phone": None},
    )
    assert duplicate.status_code == 409

    # Mass-assignment / extra fields are rejected.
    for extra in (
        {"role_id": 2},
        {"role": "ADMIN"},
        {"is_active": False},
        {"username": "hijack"},
        {"password": "New-password-123"},
        {"id": 999},
    ):
        resp = identity_client.put(
            "/user/profile",
            headers=auth,
            json={"full_name": "Khách Hàng Mới", "email": "customer.new@example.com", "phone": None, **extra},
        )
        assert resp.status_code == 422, extra

    identity_settings.writes_enabled = False
    assert (
        identity_client.put(
            "/user/profile",
            headers=auth,
            json={"full_name": "Frozen", "email": "customer.new@example.com", "phone": None},
        ).status_code
        == 503
    )


def test_customer_password_change_rotates_session_and_revokes_all_prior_sessions(
    identity_client, identity_store
):
    import os

    register(identity_client)
    s1_pair, s1_rt, _ = login_with_cookie(identity_client)
    s2_pair, s2_rt, _ = login_with_cookie(identity_client)
    s1_sid = jwt.get_unverified_claims(s1_rt)["sid"]

    resp = identity_client.put(
        "/user/password",
        headers=bearer(s1_pair),
        json={"current_password": "Strong-test-password", "new_password": "Updated-test-password"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "refresh_token" not in body
    assert body["token_type"] == "bearer"
    new_access = body["access_token"]
    new_rt = resp.cookies["refresh_token"]
    assert new_access != s1_pair["access_token"]
    assert new_rt != s1_rt
    assert "httponly" in resp.headers["set-cookie"].lower()

    # All prior sessions (current old session and other devices) are revoked immediately.
    private = {"X-Service-Key": os.environ["BOOKING_SERVICE_KEY"]}
    for old_pair, old_rt in ((s1_pair, s1_rt), (s2_pair, s2_rt)):
        assert identity_client.get("/auth/me", headers=bearer(old_pair)).status_code == 401
        assert identity_client.post("/auth/refresh", cookies={"refresh_token": old_rt}).status_code == 401
        assert (
            identity_client.post(
                "/internal/v1/auth/introspect", headers=private, json={"token": old_pair["access_token"]}
            ).status_code
            == 401
        )
    with Session(identity_store) as db:
        assert db.get(LoginSession, s1_sid).revoked_at is not None

    # New rotated session works normally.
    assert identity_client.get("/auth/me", headers={"Authorization": "Bearer " + new_access}).status_code == 200
    refreshed = identity_client.post("/auth/refresh", cookies={"refresh_token": new_rt})
    assert refreshed.status_code == 200

    # Old password fails; new password logs in.
    assert (
        identity_client.post("/auth/login", data={"username": "customer", "password": "Strong-test-password"}).status_code
        == 401
    )
    assert (
        identity_client.post("/auth/login", data={"username": "customer", "password": "Updated-test-password"}).status_code
        == 200
    )


def test_password_change_validation_wrong_current_rate_limit_and_deferred_lock(
    identity_client, identity_store, identity_cache, monkeypatch
):
    from sqlalchemy import event
    from identity_service import tokens

    user = register(identity_client)
    pair = login(identity_client)
    auth = bearer(pair)

    # Same password returns 400 only after verifying current_password.
    same = identity_client.put(
        "/user/password",
        headers=auth,
        json={"current_password": "Strong-test-password", "new_password": "Strong-test-password"},
    )
    assert same.status_code == 400

    # Oversized (>72 UTF-8 bytes) or too short (<8 chars) new password returns 422.
    assert (
        identity_client.put(
            "/user/password",
            headers=auth,
            json={"current_password": "Strong-test-password", "new_password": "short"},
        ).status_code
        == 422
    )
    assert (
        identity_client.put(
            "/user/password",
            headers=auth,
            json={"current_password": "Strong-test-password", "new_password": "ắ" * 25},
        ).status_code
        == 422
    )

    # Wrong current password returns 400 (never 401) and rate-limits after 5 failures.
    for _ in range(5):
        wrong = identity_client.put(
            "/user/password",
            headers={**auth, "X-Real-IP": "203.0.113.70"},
            json={"current_password": "wrong-password", "new_password": "New-password-123"},
        )
        assert wrong.status_code == 400

    limited = identity_client.put(
        "/user/password",
        headers={**auth, "X-Real-IP": "203.0.113.71"},
        json={"current_password": "Strong-test-password", "new_password": "New-password-123"},
    )
    assert limited.status_code == 429
    assert int(limited.headers["retry-after"]) > 0

    # Redis outage fails closed with 503.
    identity_cache.fail = True
    assert (
        identity_client.put(
            "/user/password",
            headers={**auth, "X-Real-IP": "203.0.113.72"},
            json={"current_password": "Strong-test-password", "new_password": "New-password-123"},
        ).status_code
        == 503
    )
    identity_cache.fail = False
    identity_cache.counts.clear()
    identity_cache.ttls.clear()

    # Verify DB FOR UPDATE lock is acquired only AFTER bcrypt verify/hash.
    statements_before = []
    statements_after = []
    seen_verify = False
    real_verify = tokens.passwords.verify

    def before_cursor_execute(conn, cursor, statement, parameters, context, executemany):
        if "FROM users" in statement:
            (statements_after if seen_verify else statements_before).append(statement)

    def spy_verify(secret, hash_value):
        nonlocal seen_verify
        seen_verify = True
        return real_verify(secret, hash_value)

    event.listen(identity_store, "before_cursor_execute", before_cursor_execute)
    monkeypatch.setattr(tokens.passwords, "verify", spy_verify)
    try:
        ok = identity_client.put(
            "/user/password",
            headers={**auth, "X-Real-IP": "203.0.113.73"},
            json={"current_password": "Strong-test-password", "new_password": "New-password-123"},
        )
        assert ok.status_code == 200
    finally:
        event.remove(identity_store, "before_cursor_execute", before_cursor_execute)

    assert statements_before and all("FOR UPDATE" not in s for s in statements_before)
    assert any("FOR UPDATE" in s for s in statements_after)

    # TOCTOU: if account is deactivated during bcrypt verify, password change is rejected with 403.
    fresh_auth = bearer(ok.json())

    def lock_during_verify(secret, hash_value):
        res = real_verify(secret, hash_value)
        with Session(identity_store) as side_db:
            row = side_db.get(User, user["id"])
            row.is_active = False
            side_db.commit()
        return res

    monkeypatch.setattr(tokens.passwords, "verify", lock_during_verify)
    raced = identity_client.put(
        "/user/password",
        headers={**fresh_auth, "X-Real-IP": "203.0.113.74"},
        json={"current_password": "New-password-123", "new_password": "Another-password-123"},
    )
    assert raced.status_code == 403


def test_login_rejects_stale_password_hash_when_password_changes_during_verify(
    identity_client, identity_store, monkeypatch
):
    from identity_service import tokens

    user = register(identity_client)
    real_verify = tokens.passwords.verify

    def change_password_during_verify(secret, hash_value):
        ok = real_verify(secret, hash_value)
        if ok:
            with Session(identity_store) as side_db:
                row = side_db.get(User, user["id"])
                row.password = tokens.passwords.hash("Updated-test-password")
                side_db.commit()
        return ok

    monkeypatch.setattr(tokens.passwords, "verify", change_password_during_verify)
    resp = identity_client.post(
        "/auth/login",
        data={"username": "customer", "password": "Strong-test-password"},
        headers={"X-Real-IP": "203.0.113.75"},
    )
    assert resp.status_code == 401
    with Session(identity_store) as db:
        assert db.scalar(select(LoginSession).where(LoginSession.user_id == user["id"])) is None


def test_failed_logins_do_not_exhaust_password_change_rate_limit(identity_client):
    user = register(identity_client)
    auth = bearer(login(identity_client))

    for idx in range(20):
        username = (
            str(user["id"])
            if idx < 5
            else (f"password-change:{user['id']}" if idx < 10 else f"intruder-{idx}")
        )
        failed = identity_client.post(
            "/auth/login",
            data={"username": username, "password": "wrong-password"},
            headers={"X-Real-IP": "203.0.113.80"},
        )
        assert failed.status_code == 401

    assert (
        identity_client.post(
            "/auth/login",
            data={"username": "customer", "password": "Strong-test-password"},
            headers={"X-Real-IP": "203.0.113.80"},
        ).status_code
        == 429
    )
    ok = identity_client.put(
        "/user/password",
        headers={**auth, "X-Real-IP": "203.0.113.80"},
        json={"current_password": "Strong-test-password", "new_password": "New-password-123"},
    )
    assert ok.status_code == 200


def test_concurrent_profile_update_reloads_locked_row_with_populate_existing(
    identity_client, identity_store, monkeypatch
):
    from identity_service import tokens

    user = register(identity_client)
    auth = bearer(login(identity_client))
    real_validate = tokens.validate
    mutated = False

    def validate_and_side_edit(db, settings, token, kind="access", *, lock=False):
        nonlocal mutated
        result = real_validate(db, settings, token, kind, lock=lock)
        if not mutated:
            mutated = True
            with Session(identity_store) as side_db:
                row = side_db.get(User, user["id"])
                row.full_name = "Concurrent Edit"
                side_db.commit()
        return result

    monkeypatch.setattr(tokens, "validate", validate_and_side_edit)
    resp = identity_client.put(
        "/user/profile",
        headers=auth,
        json={"full_name": "Customer", "email": user["email"], "phone": None},
    )
    assert resp.status_code == 200
    assert resp.json()["full_name"] == "Customer"
    with Session(identity_store) as db:
        assert db.get(User, user["id"]).full_name == "Customer"

