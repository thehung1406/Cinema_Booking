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
from identity_support import register, login, login_with_cookie, bearer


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
    with TestClient(create_app(prod_settings, engine=identity_store), base_url="https://testserver") as secure_client:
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
