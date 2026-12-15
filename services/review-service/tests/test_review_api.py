from datetime import timedelta
import json
import httpx
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select
from sqlalchemy import event, func
from cinema_platform.events import OutboxRecord
from review_service.main import create_app
from review_service.models import Review, ReviewSentiment, utcnow
from review_service.worker import process_one

HEADERS = {"Authorization": "Bearer test-only"}
PREDICTOR = (lambda text: {"positive": .9, "neutral": .05, "negative": .05}, "test-fixture-model")


def client_for(store, settings, read=None, auth=None):
    state = {"user_id": 1, "role": "USER", "is_active": True, "permissions": []}
    def reads(request):
        if "/films/" in request.url.path:
            if request.url.path.endswith("/999"):
                return httpx.Response(404)
            return httpx.Response(200, json={"id": 1, "title": "Phim test", "image": None})
        if request.url.path.endswith("/candidates"):
            films = [] if request.url.params.get("theater_id") == "999" else [{"id": 1, "title": "Phim test", "image": None}]
            return httpx.Response(200, json=films)
        return httpx.Response(200, json=[r | {"author": f"User {r['user_id']}", "author_avatar": "https://example.org/avatar.png", "verified_purchase": True}
            for r in json.loads(request.content)["items"]])
    app = create_app(settings, engine=store, auth_transport=httpx.MockTransport(auth or (lambda request: httpx.Response(200, json=state))),
        read_transport=httpx.MockTransport(read or reads))
    return TestClient(app), state


def test_permissions_ownership_edit_delete_recreate(review_store, review_settings):
    client, state = client_for(review_store, review_settings)
    with client:
        assert client.post("/films/1/reviews", json={"content": "Phim rất hay"}).status_code == 401
        assert client.post("/films/999/reviews", headers=HEADERS, json={"content": "Phim rất hay"}).status_code == 404
        saved = client.post("/films/1/reviews", headers=HEADERS, json={"content": "Phim rất hay"})
        assert saved.status_code == 201 and saved.json()["verified_purchase"]
        assert saved.json()['author_avatar'] == 'https://example.org/avatar.png'
        rid = saved.json()["id"]
        assert saved.json()["moderation_status"] == "approved"
        assert len(client.get("/films/1/reviews").json()) == 1
        assert client.get("/films/1/reviews/mine", headers=HEADERS).json()["id"] == rid
        assert client.post("/films/1/reviews", headers=HEADERS, json={"content": "Bị trùng"}).status_code == 409
        state["permissions"] = ["reviews.moderate"]
        assert client.get("/reviews", headers=HEADERS).json()["total"] == 1
        assert len(client.get("/films/1/reviews").json()) == 1
        state["user_id"] = 2
        state["permissions"] = []
        assert client.get("/films/1/reviews/mine", headers=HEADERS).json() is None
        assert client.patch(f"/reviews/{rid}", headers=HEADERS, json={"content": "Sửa trái phép", "content_version": 1}).status_code == 403
        assert client.delete(f"/reviews/{rid}", headers=HEADERS).status_code == 403
        state["user_id"] = 1
        edited = client.patch(f"/reviews/{rid}", headers=HEADERS, json={"content": "Nội dung thay đổi", "content_version": 1})
        assert edited.status_code == 200 and edited.json()["content_version"] == 2 and edited.json()["moderation_status"] == "approved"
        assert client.delete(f"/reviews/{rid}", headers=HEADERS).status_code == 204
        assert client.get("/films/1/reviews/mine", headers=HEADERS).json() is None
        recreated = client.post("/films/1/reviews", headers=HEADERS, json={"content": "Viết đánh giá lại"})
        assert recreated.status_code == 201 and recreated.json()["id"] == rid and recreated.json()["content_version"] == 4
        state["permissions"] = []
        assert client.get("/reviews", headers=HEADERS).status_code == 403
        state["is_active"] = False
        assert client.get("/films/1/reviews/mine", headers=HEADERS).status_code == 403
    with Session(review_store) as db:
        events = db.exec(select(OutboxRecord).order_by(OutboxRecord.aggregate_version)).all()
        assert [r.aggregate_version for r in events] == list(range(1, 5))
        assert all("content" not in r.payload["data"] and "user_id" not in r.payload["data"] for r in events)


def test_unverified_user_cannot_create_review_and_eligibility_reflects_purchase(review_store, review_settings):
    def unverified_reads(request):
        if "/films/" in request.url.path:
            if request.url.path.endswith("/999"):
                return httpx.Response(404)
            return httpx.Response(200, json={"id": 1, "title": "Phim test", "image": None})
        return httpx.Response(200, json=[
            r | {"author": f"User {r['user_id']}", "author_avatar": None, "verified_purchase": r["user_id"] == 1}
            for r in json.loads(request.content)["items"]
        ])

    client, state = client_for(review_store, review_settings, read=unverified_reads)
    with client:
        assert client.get("/films/1/reviews/eligibility").status_code == 401
        assert client.get("/films/999/reviews/eligibility", headers=HEADERS).status_code == 404
        assert client.get("/films/1/reviews/eligibility", headers=HEADERS).json() == {"eligible": True}
        state["user_id"] = 2
        assert client.get("/films/1/reviews/eligibility", headers=HEADERS).json() == {"eligible": False}
        assert client.post("/films/1/reviews", headers=HEADERS, json={"content": "Chưa mua vé"}).status_code == 403
    with Session(review_store) as db:
        assert db.scalar(select(func.count()).select_from(Review)) == 0
        assert db.scalar(select(func.count()).select_from(OutboxRecord)) == 0


def test_review_is_public_while_sentiment_is_pending(review_store, review_settings):
    client, _ = client_for(review_store, review_settings)
    with client:
        response = client.post("/films/1/reviews", headers=HEADERS, json={"content": "Phim hay."})
        assert response.status_code == 201
        first = response.json()
        assert first["moderation_status"] == "approved" and first["analysis_status"] == "pending"
        assert [item["content"] for item in client.get("/films/1/reviews").json()] == ["Phim hay."]
        assert process_one(review_store, review_settings, PREDICTOR) == "succeeded"

        response = client.patch(f'/reviews/{first["id"]}', headers=HEADERS, json={
            "content": "Phim hay lắm.",
            "content_version": first["content_version"],
        })
        assert response.status_code == 200
        edited = response.json()
        assert edited["moderation_status"] == "approved" and edited["analysis_status"] == "pending"
        assert [item["content"] for item in client.get("/films/1/reviews").json()] == ["Phim hay lắm."]


def test_analysis_ranking_window_and_reporting_semantics(review_store, review_settings):
    review_settings.sentiment_min_reviews = 1
    client, state = client_for(review_store, review_settings)
    with client:
        rid = client.post("/films/1/reviews", headers=HEADERS, json={"content": "Bộ phim hay lắm"}).json()["id"]
        assert process_one(review_store, review_settings, PREDICTOR) == "succeeded"
        assert process_one(review_store, review_settings, PREDICTOR) is False
        summary = client.get("/films/1/sentiment-summary").json()
        assert summary["total"] == summary["positive"] == 1
        assert client.get("/films/positive-trending").json()[0]["film_id"] == 1
        assert client.get("/films/positive-trending?theater_id=999").json() == []
        import os
        gateway_headers = {"X-Service-Key": os.environ["GATEWAY_SERVICE_KEY"]}
        ai_headers = {"X-Service-Key": os.environ["AI_SERVICE_KEY"]}
        # Reporting date filters use Vietnam calendar days, including after local
        # midnight while UTC is still on the preceding day.
        from zoneinfo import ZoneInfo
        local_day = utcnow().astimezone(ZoneInfo("Asia/Ho_Chi_Minh")).date()
        body = {"start_date": (local_day-timedelta(days=1)).isoformat(), "end_date": local_day.isoformat()}
        assert client.post("/internal/v1/report-sentiments", json=body).status_code == 401
        assert client.post("/internal/v1/report-sentiments", json=body, headers=ai_headers).status_code == 403
        assert client.get("/internal/v1/positive-films", headers=ai_headers).status_code == 200
        report = client.post("/internal/v1/report-sentiments", json=body, headers=gateway_headers).json()
        assert report == {"positive": 1, "neutral": 0, "negative": 0, "total": 1, "pending": 0, "coverage": 100}
        assert client.post("/internal/v1/report-sentiments", json=body | {"film_ids": []}, headers=gateway_headers).json()["total"] == 0
        with Session(review_store) as db:
            review = db.get(Review, rid)
            review.updated_at = utcnow()-timedelta(days=40)
            db.commit()
        assert client.get("/films/1/sentiment-summary").json()["total"] == 0
        assert client.get("/films/1/sentiment-summary?window_days=60").json()["total"] == 1
        assert client.post("/internal/v1/report-sentiments", json=body, headers=gateway_headers).json()["total"] == 0


@pytest.mark.parametrize("outage", ["read", "auth"])
def test_upstream_failure_and_freeze_do_not_create_review(review_store, review_settings, outage):
    def unavailable(request):
        raise httpx.ConnectError("isolated outage", request=request)
    client, state = client_for(review_store, review_settings, **{outage: unavailable})
    with client:
        assert client.post("/films/1/reviews", headers=HEADERS, json={"content": "Phim hay lắm"}).status_code == 503
    review_settings.writes_enabled = False
    client, _ = client_for(review_store, review_settings)
    with client:
        assert client.post("/films/1/reviews", headers=HEADERS, json={"content": "Phim hay lắm"}).status_code == 503
    with Session(review_store) as db:
        assert db.scalar(select(func.count()).select_from(Review)) == 0
        assert db.scalar(select(func.count()).select_from(OutboxRecord)) == 0


def test_sentiment_demo_compares_two_models_without_creating_reviews(review_store, review_settings, monkeypatch):
    from review_service import predictor

    review_settings.sentiment_demo_lr_path = "/demo/lr"
    review_settings.sentiment_demo_visobert_path = "/demo/visobert"
    calls = []
    loaded = []
    content = "Diễn xuất tốt nhưng kịch bản kéo dài."

    def load(backend, path, *, reject_truncation=False):
        loaded.append((backend, path, reject_truncation))

        def predict(text):
            if reject_truncation and len(text) > 100:
                raise predictor.InputTooLong
            calls.append((backend, path, text))
            return {"positive": .1, "neutral": .2, "negative": .7}

        return predict, backend + "-demo"

    monkeypatch.setattr(predictor, "load_predictor", load)
    client, identity = client_for(review_store, review_settings)
    with client:
        assert loaded == [("sklearn", "/demo/lr", False), ("transformers", "/demo/visobert", True)]
        assert client.post("/reviews/sentiment/demo", headers=HEADERS, json={"content": content}).status_code == 403
        identity["permissions"] = ["reviews.moderate"]
        assert client.get("/reviews/sentiment/pending", headers=HEADERS).json()["demo_enabled"]
        result = client.post("/reviews/sentiment/demo", headers=HEADERS, json={"content": content})
        assert result.status_code == 200
        assert [item["model_version"] for item in result.json()["predictions"]] == ["sklearn-demo", "transformers-demo"]
        assert calls == [("sklearn", "/demo/lr", content), ("transformers", "/demo/visobert", content)]
        result = client.post("/reviews/sentiment/demo", headers=HEADERS, json={"content": content * 10})
        assert result.status_code == 400
        assert "ViSoBERT" in result.json()["detail"]
        assert client.post("/reviews/sentiment/demo", headers=HEADERS, json={"content": content}).status_code == 200
    assert len(loaded) == 2
    with Session(review_store) as db:
        assert db.exec(select(func.count()).select_from(Review)).one() == 0
        assert db.exec(select(func.count()).select_from(ReviewSentiment)).one() == 0


def test_unreadable_demo_artifact_keeps_management_available(review_store, review_settings, tmp_path):
    review_settings.sentiment_demo_lr_path = str(tmp_path / "missing-lr")
    review_settings.sentiment_demo_visobert_path = str(tmp_path / "missing-visobert")
    client, identity = client_for(review_store, review_settings)
    identity["permissions"] = ["reviews.moderate"]
    with client:
        pending = client.get("/reviews/sentiment/pending", headers=HEADERS)
        assert pending.status_code == 200 and pending.json()["demo_enabled"]
        demo = client.post("/reviews/sentiment/demo", headers=HEADERS, json={"content": "Phim rất hay"})
        assert demo.status_code == 503


def test_report_sentiments_uses_single_query_and_counts_all_states(review_store, review_settings):
    import os
    from zoneinfo import ZoneInfo

    now = utcnow()
    local_day = now.astimezone(ZoneInfo("Asia/Ho_Chi_Minh")).date()
    with Session(review_store) as db:
        rows = [
            Review(user_id=1, film_id=10, content="Rất hay", content_version=1, moderation_status="approved", is_deleted=False, created_at=now, updated_at=now),
            Review(user_id=2, film_id=10, content="Bình thường", content_version=1, moderation_status="approved", is_deleted=False, created_at=now, updated_at=now),
            Review(user_id=3, film_id=10, content="Tệ", content_version=1, moderation_status="approved", is_deleted=False, created_at=now, updated_at=now),
            Review(user_id=4, film_id=10, content="Chờ phân tích", content_version=1, moderation_status="approved", is_deleted=False, created_at=now, updated_at=now),
            Review(user_id=5, film_id=10, content="Lỗi phân tích", content_version=1, moderation_status="approved", is_deleted=False, created_at=now, updated_at=now),
            Review(user_id=6, film_id=10, content="Đã sửa nội dung", content_version=2, moderation_status="approved", is_deleted=False, created_at=now, updated_at=now),
            Review(user_id=7, film_id=10, content="Đã xóa", content_version=1, moderation_status="approved", is_deleted=True, created_at=now, updated_at=now),
            Review(user_id=8, film_id=10, content="Bị ẩn", content_version=1, moderation_status="rejected", is_deleted=False, created_at=now, updated_at=now),
        ]
        db.add_all(rows)
        db.flush()
        db.add_all([
            ReviewSentiment(review_id=rows[0].id, content_version=1, status="succeeded", label="positive", updated_at=now),
            ReviewSentiment(review_id=rows[1].id, content_version=1, status="succeeded", label="neutral", updated_at=now),
            ReviewSentiment(review_id=rows[2].id, content_version=1, status="succeeded", label="negative", updated_at=now),
            ReviewSentiment(review_id=rows[3].id, content_version=1, status="pending", label=None, updated_at=now),
            ReviewSentiment(review_id=rows[4].id, content_version=1, status="failed", label=None, updated_at=now),
            ReviewSentiment(review_id=rows[5].id, content_version=1, status="succeeded", label="positive", updated_at=now),
            ReviewSentiment(review_id=rows[6].id, content_version=1, status="succeeded", label="positive", updated_at=now),
            ReviewSentiment(review_id=rows[7].id, content_version=1, status="succeeded", label="positive", updated_at=now),
        ])
        db.commit()

    client, _ = client_for(review_store, review_settings)
    gateway_headers = {"X-Service-Key": os.environ["GATEWAY_SERVICE_KEY"]}
    body = {"start_date": local_day.isoformat(), "end_date": local_day.isoformat(), "film_ids": [10]}
    statements = []

    def record_sql(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    with client:
        event.listen(review_store, "before_cursor_execute", record_sql)
        try:
            res = client.post("/internal/v1/report-sentiments", json=body, headers=gateway_headers)
        finally:
            event.remove(review_store, "before_cursor_execute", record_sql)

    assert res.status_code == 200, res.text
    assert len(statements) == 1
    assert res.json() == {
        "positive": 1,
        "neutral": 1,
        "negative": 1,
        "total": 6,
        "pending": 3,
        "coverage": 50.0,
    }
