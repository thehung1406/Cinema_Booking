import asyncio

import httpx
import pytest
from cinema_platform.auth import AuthClient, AuthError

KEY = "isolated-internal-service-key-for-tests-only"


def test_identity_timeout_and_malformed_response_fail_closed():
    async def run(handler):
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with pytest.raises(AuthError) as failure:
                await AuthClient(client, "http://identity", KEY).introspect("token", "notifications.manage")
            assert failure.value.status_code == 503
    asyncio.run(run(lambda request: httpx.Response(200, json={"role": "ADMIN"})))
    def timeout(request):
        raise httpx.ReadTimeout("private connection", request=request)
    asyncio.run(run(timeout))


def test_permissions_and_active_account_are_checked_on_every_call():
    state = {"user_id": 1, "role": "ADMIN", "permissions": ["notifications.manage"], "is_active": True}
    calls = []
    def handler(request):
        calls.append(request)
        assert request.headers["x-service-key"] == KEY
        return httpx.Response(200, json=state)
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            adapter = AuthClient(client, "http://identity", KEY)
            assert (await adapter.introspect("token", "notifications.manage")).user_id == 1
            state["permissions"] = []
            with pytest.raises(AuthError) as failure:
                await adapter.introspect("token", "notifications.manage")
            assert failure.value.status_code == 403
            state["is_active"] = False
            with pytest.raises(AuthError) as failure:
                await adapter.introspect("token")
            assert failure.value.status_code == 403
    asyncio.run(run())
    assert len(calls) == 3


@pytest.mark.parametrize("status,expected", [(401,401),(403,403),(404,503),(500,503),(307,503)])
def test_identity_http_errors_are_not_treated_as_authenticated(status, expected):
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(status))) as client:
            with pytest.raises(AuthError) as failure:
                await AuthClient(client, "http://identity", KEY).introspect("token")
            assert failure.value.status_code == expected
    asyncio.run(run())


def test_verify_service_caller_enforces_hash_identity_allowlist_and_fail_closed():
    from cinema_platform.auth import hash_service_key, verify_service_caller

    ai_key = "isolated-ai-service-key-32-characters-test-only"
    booking_key = "isolated-booking-service-key-32-characters-test"
    unknown_key = "isolated-unknown-service-key-32-characters-test"
    hashes = {
        "ai": hash_service_key(ai_key),
        "booking": hash_service_key(booking_key),
    }

    assert len(hashes["ai"]) == 64 and hashes["ai"] == hashes["ai"].lower()
    assert verify_service_caller(booking_key, hashes, {"booking", "review"}) == "booking"

    # Recognized caller not in endpoint allowlist -> 403
    with pytest.raises(AuthError) as forbidden:
        verify_service_caller(ai_key, hashes, {"booking", "review"})
    assert forbidden.value.status_code == 403

    # Missing, short, oversized, or unrecognized key -> 401
    for bad in ("", "short-key", "x" * 513, unknown_key):
        with pytest.raises(AuthError) as unauth:
            verify_service_caller(bad, hashes, {"booking"})
        assert unauth.value.status_code == 401

    # Misconfigured caller hash maps fail closed -> 503
    dup_hash = hashes["ai"]
    for bad_map in (
        {},
        {"ai": "not-a-sha256"},
        {"ai": hashes["ai"].upper()},
        {"": hashes["ai"]},
        {"ai": dup_hash, "booking": dup_hash},
    ):
        with pytest.raises(AuthError) as misconf:
            verify_service_caller(ai_key, bad_map, {"ai"})
        assert misconf.value.status_code == 503

    # Programming error: empty allowlist -> ValueError
    with pytest.raises(ValueError):
        verify_service_caller(ai_key, hashes, set())


def test_require_service_caller_fastapi_dependency_maps_status_codes_and_dynamic_hashes():
    from fastapi import Depends, FastAPI
    from fastapi.testclient import TestClient
    from cinema_platform.auth import hash_service_key, require_service_caller

    ai_key = "isolated-ai-service-key-32-characters-test-only"
    booking_key = "isolated-booking-service-key-32-characters-test"
    state = {"hashes": {"ai": hash_service_key(ai_key), "booking": hash_service_key(booking_key)}}

    app = FastAPI()

    @app.get("/profiles")
    def profiles(caller: str = Depends(require_service_caller(lambda: state["hashes"], {"booking"}))):
        return {"caller": caller}

    with TestClient(app) as client:
        assert client.get("/profiles").status_code == 401
        assert client.get("/profiles", headers={"X-Service-Key": ai_key}).status_code == 403
        ok = client.get("/profiles", headers={"X-Service-Key": booking_key})
        assert ok.status_code == 200 and ok.json() == {"caller": "booking"}
        state["hashes"] = {}
        assert client.get("/profiles", headers={"X-Service-Key": booking_key}).status_code == 503


def test_extract_client_ip_normalizes_real_ip_and_rejects_invalid_values():
    from types import SimpleNamespace
    from cinema_platform.auth import extract_client_ip

    def req(real_ip=None, peer="172.18.0.2"):
        headers = {"x-real-ip": real_ip} if real_ip is not None else {}
        client = SimpleNamespace(host=peer) if peer is not None else None
        return SimpleNamespace(headers=headers, client=client)

    assert extract_client_ip(req("203.0.113.42")) == "203.0.113.42"
    assert extract_client_ip(req("::ffff:203.0.113.42")) == "203.0.113.42"
    assert extract_client_ip(req("2001:0db8::0001")) == "2001:db8::1"
    assert extract_client_ip(req("not-an-ip", peer="198.51.100.7")) == "198.51.100.7"
    assert extract_client_ip(req(None, peer="testclient"), require_valid_ip=True) == "127.0.0.1"
    assert extract_client_ip(req(None, peer="testclient"), require_valid_ip=False) == "testclient"
    assert extract_client_ip(req(None, peer=None), require_valid_ip=True) == "127.0.0.1"
    assert extract_client_ip(req(None, peer=None), require_valid_ip=False, fallback="unknown") == "unknown"
