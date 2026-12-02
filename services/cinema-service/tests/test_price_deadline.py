from time import time

import httpx
import pytest
from anyio import sleep_forever
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from cinema_service import price_deadline, service
from cinema_service.config import Settings
from cinema_service.main import create_app
from cinema_service.models import SeatType, Showtime
from test_cinema_protocol import Peer, seed


AUTH = {"Authorization": "Bearer test"}


def app_with_identity(engine, **kwargs):
    def introspect(_):
        return httpx.Response(
            200,
            json={
                "user_id": 91,
                "role": "ADMIN",
                "permissions": ["showtimes.manage", "seat_types.manage"],
                "is_active": True,
            },
        )

    return create_app(
        Settings(writes_enabled=True, service_key="k" * 32),
        engine=engine,
        auth_transport=httpx.MockTransport(introspect),
        **kwargs,
    )


@pytest.mark.parametrize(
    ("url", "body"),
    [
        ("/admin/prices/1", {"room_id": 1, "name": "Standard", "base_price": 90000}),
        ("/seat-types/1/price", {"base_price": 90000}),
    ],
)
def test_price_deadline_cancels_slow_booking_call_before_commit(cinema_store, url, body):
    seed(cinema_store)
    calls = []
    cancelled = []

    async def booking(request):
        action = request.url.path.rsplit("/", 1)[-1]
        calls.append(action)
        if action == "close":
            return httpx.Response(200, json={"epoch": 1, "is_open": False})
        if action == "state":
            try:
                await sleep_forever()
            finally:
                cancelled.append(action)
        pytest.fail(f"Unexpected Booking action: {action}")

    app = app_with_identity(cinema_store, price_transport=httpx.MockTransport(booking))
    with TestClient(app, headers=AUTH) as client:
        result = client.put(url, json=body, headers={price_deadline.HEADER: str(time() + 1)})

    assert result.status_code == 503, result.text
    assert calls == ["close", "state"]
    assert cancelled == ["state"]
    with Session(cinema_store) as db:
        assert db.get(SeatType, 1).base_price == 75000
        show = db.get(Showtime, 1)
        assert (show.sales_state, show.sales_version) == ("CLOSED", 0)


def test_committed_price_can_be_published_after_deadline(cinema_store, monkeypatch):
    seed(cinema_store)
    now = 0
    monkeypatch.setattr(price_deadline, "monotonic", lambda: now)

    class SlowInstall(Peer):
        def install(self, payload, epoch):
            nonlocal now
            super().install(payload, epoch)
            now += 29

    app = app_with_identity(cinema_store)
    with TestClient(app, headers=AUTH) as client:
        peer = app.state.clients = SlowInstall()
        changed = client.put(
            "/admin/prices/1", json={"room_id": 1, "name": "Standard", "base_price": 90000}
        )
        assert changed.status_code == 503, changed.text
        assert "Giá đã được lưu" in changed.json()["detail"]
        assert peer.calls == ["close", "state", "import"]
        with Session(cinema_store) as db:
            show = db.get(Showtime, 1)
            assert db.get(SeatType, 1).base_price == 90000
            assert (show.sales_version, show.sales_state) == (1, "CLOSED")

        published = client.post("/admin/showtimes/1/sales/publish")
        assert published.status_code == 200, published.text
        assert published.json()["sales_version"] == 1
        assert peer.calls[-1] == "open"


def test_room_lock_wait_honors_price_deadline(cinema_store):
    seed(cinema_store)
    app = app_with_identity(cinema_store)
    lock = text("SELECT pg_advisory_xact_lock(:namespace, 1)")
    body = {"room_id": 1, "name": "Standard", "base_price": 90000}
    with TestClient(app, headers=AUTH) as client:
        peer = app.state.clients = Peer()
        with cinema_store.begin() as connection:
            connection.execute(lock, {"namespace": service.ROOM_LOCK_NAMESPACE})
            result = client.put(
                "/admin/prices/1", json=body, headers={price_deadline.HEADER: str(time() + 1)}
            )
            assert result.status_code == 503, result.text
            assert peer.calls == []
        assert client.put("/admin/prices/1", json=body).status_code == 200


def test_gateway_deadline_can_exceed_default(monkeypatch):
    monkeypatch.setattr(price_deadline, "monotonic", lambda: 0)
    monkeypatch.setattr(price_deadline, "time", lambda: 1000)
    assert price_deadline.resolve(None) == 28
    assert price_deadline.resolve("1058") == 58
