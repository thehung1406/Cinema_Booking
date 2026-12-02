from datetime import date, timedelta
from decimal import Decimal
import os
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from catalog_service import service
from catalog_service.models import Film, Format, utcnow
from catalog_service.schemas import FoodWrite, QuoteRequest
from catalog_support import HEADERS, film_body


def caller_headers(caller):
    return {"X-Service-Key": os.environ[f"{caller.upper()}_SERVICE_KEY"]}


def test_public_films_menu_search_and_authorization(catalog_client, catalog_settings):
    client = catalog_client
    films = client.get("/films/").json()
    assert films[0]["title"] == "Catalog Film" and films[0]["genre"] == "Drama"
    assert "catalog_version" not in films[0]
    assert client.get("/films/1").json()["formats"] == ["2D"]
    assert client.get("/films/999").status_code == 404
    assert len(client.get("/food-items").json()) == 3
    assert client.get("/admin/catalog").status_code == 401
    assert client.get("/admin/catalog", headers=HEADERS).json()["formats"][0]["code"] == "2D"
    client.auth_state["permissions"] = ["rooms.manage"]
    assert client.get("/admin/catalog", headers=HEADERS).status_code == 200
    assert client.post("/admin/films", headers=HEADERS, json=film_body()).status_code == 403
    assert client.post("/internal/v1/films/batch", json={"ids": [1]}).status_code == 401
    facts = client.post("/internal/v1/films/batch", headers=caller_headers("ai"), json={"ids": [1]}).json()
    assert facts[0]["catalog_version"] == 1
    cinema_facts = client.post("/internal/v1/films/batch", headers=caller_headers("cinema"), json={"ids": [1]})
    assert cinema_facts.status_code == 200
    assert cinema_facts.json()[0]["catalog_version"] == 1
    gw_facts = client.post("/internal/v1/films/batch", headers=caller_headers("gateway"), json={"ids": [1], "include_retired": True})
    assert gw_facts.status_code == 200
    assert gw_facts.json()[0]["title"] == "Catalog Film"
    assert client.post("/internal/v1/schedule-bindings", headers=caller_headers("cinema"), json={}).status_code == 404
    assert client.get("/internal/v1/food-quotes/123", headers=caller_headers("booking")).status_code == 404
    assert client.post("/internal/v1/food-quotes", headers=caller_headers("ai"), json={"selections": []}).status_code == 403


def test_upcoming_search_only_returns_future_releases_in_date_order(catalog_client, catalog_settings):
    today = utcnow().astimezone(ZoneInfo("Asia/Ho_Chi_Minh")).date()
    for days, title in [(8, "Later release"), (3, "Next release"), (-40, "Past release")]:
        response = catalog_client.post("/admin/films", headers=HEADERS, json=film_body(
            title=title, release_date=(today + timedelta(days=days)).isoformat(),
            end_date=(today + timedelta(days=days + 30)).isoformat(),
        ))
        assert response.status_code == 201
    result = catalog_client.post("/internal/v1/films/search", headers=caller_headers("ai"),
                                 json={"upcoming": True, "genre": "Drama", "limit": 2})
    assert [film["title"] for film in result.json()] == ["Next release", "Later release"]


def test_film_create_edit_soft_retire_preserves_id_and_no_auth_role_escalation(catalog_client, catalog_store):
    client = catalog_client
    created = client.post("/admin/films", headers=HEADERS, json=film_body(title="New film"))
    assert created.status_code == 201
    film_id = created.json()["id"]
    assert film_id > 1000000
    assert client.put(f"/admin/films/{film_id}", headers=HEADERS, json=film_body(title="Updated")).json()["catalog_version"] == 2
    assert client.delete(f"/admin/films/{film_id}", headers=HEADERS).status_code == 200
    assert client.get(f"/films/{film_id}").status_code == 404
    with Session(catalog_store) as db:
        assert db.get(Film, film_id).deleted_at is not None
    client.auth_state["permissions"] = []
    assert client.get("/admin/films", headers=HEADERS).status_code == 403


def test_film_edit_and_retire_enforce_cinema_showtime_references(catalog_client, catalog_store):
    client = catalog_client
    show_date = (date.today() + timedelta(days=5)).isoformat()
    client.cinema_state["references"] = [
        {
            "showtime_id": 10,
            "format_id": 1,
            "show_date": show_date,
            "start_time": "18:00:00",
            "end_time": "20:00:00",
            "status": "ACTIVE",
        }
    ]
    assert client.delete("/admin/films/1", headers=HEADERS).status_code == 409
    with Session(catalog_store) as db:
        db.add(Format(id=2, code="3D", name="3D"))
        db.commit()
    assert client.put("/admin/films/1", headers=HEADERS, json=film_body(format_ids=[2])).status_code == 409
    assert client.put("/admin/films/1", headers=HEADERS, json=film_body(end_date=film_body()["release_date"])).status_code == 409
    assert client.put("/admin/films/1", headers=HEADERS, json=film_body(duration_minutes=121)).status_code == 409
    updated = client.put("/admin/films/1", headers=HEADERS, json=film_body(title="Renamed"))
    assert updated.status_code == 200
    assert updated.json()["title"] == "Renamed"
    assert updated.json()["catalog_version"] == 2


def test_film_edit_and_retire_fail_closed_when_cinema_unavailable(catalog_client, catalog_store):
    client = catalog_client
    client.cinema_state["status"] = 503
    assert client.delete("/admin/films/1", headers=HEADERS).status_code == 503
    assert client.put("/admin/films/1", headers=HEADERS, json=film_body(title="Should fail")).status_code == 503

    client.cinema_state["status"] = 200
    client.cinema_state["error"] = httpx.ConnectError("Cinema unreachable")
    assert client.delete("/admin/films/1", headers=HEADERS).status_code == 503
    assert client.put("/admin/films/1", headers=HEADERS, json=film_body(title="Should fail")).status_code == 503

    with Session(catalog_store) as db:
        film = db.get(Film, 1)
        assert film.title == "Catalog Film"
        assert film.deleted_at is None
        assert film.catalog_version == 1


def test_quote_computes_price_components_and_versions_statelessly(catalog_client, catalog_store, catalog_settings):
    client = catalog_client
    headers = caller_headers("booking")
    body = {"selections": [{"food_item_id": 3, "quantity": 2}]}
    first = client.post("/internal/v1/food-quotes", headers=headers, json=body).json()
    assert Decimal(first["total"]) == Decimal("50000")
    assert first["currency"] == "VND"
    assert first["version"] == 1
    assert first["lines"][0]["components"][1]["quantity"] == 2
    assert client.get("/internal/v1/food-quotes/" + first["id"], headers=headers).status_code == 404

    changed = client.put("/admin/food-items/3", headers=HEADERS, json=dict(
        name="Changed combo", category="COMBO", price="29999.99",
        components=[{"food_item_id": 1, "quantity": 2}],
    ))
    assert changed.status_code == 200

    second = client.post("/internal/v1/food-quotes", headers=headers, json=body).json()
    assert second["id"] != first["id"]
    assert Decimal(second["total"]) == Decimal("59999.98")
    assert second["lines"][0]["catalog_version"] == 2 and second["lines"][0]["components"][0]["quantity"] == 2
    assert len(second["lines"][0]["components"]) == 1

    public = client.post("/food-items/quote", headers=HEADERS, json=body)
    assert public.status_code == 200
    assert Decimal(public.json()["total"]) == Decimal("59999.98")


def test_menu_and_quote_can_overlap_but_food_write_waits(catalog_client, catalog_store, catalog_settings):
    selections = QuoteRequest.model_validate({"selections": [{"food_item_id": 3, "quantity": 2}]}).selections
    edit = FoodWrite.model_validate(dict(name="Changed combo", category="COMBO", price="29999.99",
        components=[{"food_item_id": 1, "quantity": 2}]))

    with Session(catalog_store) as reader, Session(catalog_store) as concurrent:
        assert len(service.menu(reader)) == 3
        concurrent.execute(text("SET LOCAL lock_timeout = '2s'"))
        assert len(service.menu(concurrent)) == 3
        concurrent.rollback()
        concurrent.execute(text("SET LOCAL lock_timeout = '2s'"))
        assert service.quote(concurrent, selections, catalog_settings).total == Decimal("50000")

        concurrent.execute(text("SET LOCAL lock_timeout = '500ms'"))
        with pytest.raises(OperationalError) as blocked:
            service.food_write(concurrent, edit, 3)
        assert blocked.value.orig.pgcode == "55P03"
        concurrent.rollback()
        reader.rollback()
        assert service.food_write(concurrent, edit, 3)["catalog_version"] == 2


def test_quote_waits_for_exclusive_food_write(catalog_client, catalog_store, catalog_settings, monkeypatch):
    selections = QuoteRequest.model_validate({"selections": [{"food_item_id": 3, "quantity": 2}]}).selections
    edit = FoodWrite.model_validate(dict(name="Changed combo", category="COMBO", price="29999.99",
        components=[{"food_item_id": 1, "quantity": 2}]))
    save = service.save
    with Session(catalog_store) as writer, Session(catalog_store) as reader:
        def save_after_checking_reader(db):
            if db is writer:
                reader.execute(text("SET LOCAL lock_timeout = '500ms'"))
                with pytest.raises(OperationalError) as blocked:
                    service.quote(reader, selections, catalog_settings)
                assert blocked.value.orig.pgcode == "55P03"
                reader.rollback()
            return save(db)

        monkeypatch.setattr(service, "save", save_after_checking_reader)
        service.food_write(writer, edit, 3)
        quote = service.quote(reader, selections, catalog_settings)
        assert quote.total == Decimal("59999.98")
        assert quote.lines[0]["catalog_version"] == 2
        assert quote.lines[0]["components"] == [{"food_item_id": 1, "name": "Popcorn", "quantity": 2}]


def test_quote_validation_server_price_and_component_availability(catalog_client, catalog_settings):
    client = catalog_client
    headers = caller_headers("booking")
    # Any submitted price is ignored; only ID and quantity are business input.
    result = client.post("/internal/v1/food-quotes", headers=headers, json={"selections": [{"food_item_id": 1, "quantity": 2, "unit_price": "0.01"}]}).json()
    assert Decimal(result["total"]) == Decimal("40000")
    duplicate = {"selections": [{"food_item_id": 1, "quantity": 1}] * 2}
    assert client.post("/internal/v1/food-quotes", headers=headers, json=duplicate).status_code == 400
    for quantity in [0, 21, 1.5, "2"]:
        assert client.post("/internal/v1/food-quotes", headers=headers, json={"selections": [{"food_item_id": 1, "quantity": quantity}]}).status_code == 422
    assert client.put("/admin/food-items/1", headers=HEADERS, json=dict(name="Popcorn", category="POPCORN", price="20000", is_active=False)).status_code == 200
    assert client.post("/internal/v1/food-quotes", headers=headers, json={"selections": [{"food_item_id": 3, "quantity": 1}]}).status_code == 409
    assert [row["id"] for row in client.get("/food-items").json()] == [2]


def test_maintenance_blocks_writes_but_allows_reads(catalog_client, catalog_settings):
    client = catalog_client
    booking_headers = caller_headers("booking")
    catalog_settings.writes_enabled = False
    assert client.post("/internal/v1/food-quotes", headers=booking_headers, json={"selections": []}).status_code == 503
    assert client.post("/food-items/quote", headers=HEADERS, json={"selections": []}).status_code == 503
    assert client.put("/admin/films/1", headers=HEADERS, json=film_body(title="Blocked")).status_code == 503
    assert client.delete("/admin/films/1", headers=HEADERS).status_code == 503
    assert client.get("/films/").status_code == 200
    assert client.get("/food-items").status_code == 200
