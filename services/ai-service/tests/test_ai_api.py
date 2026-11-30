from datetime import datetime, timedelta
import hashlib
import json
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy import delete, func, select, update
from sqlmodel import Session

from ai_service.main import create_app
from ai_service.models import AIConversation, AIMessage, utcnow
from ai_support import FakeCache


def client_for(store, settings, *, permissions=None, read=None, cache=None):
    state = {"user_id": 1, "role": "USER", "permissions": permissions or [], "is_active": True}
    def auth(request):
        return httpx.Response(200, json=state)
    def reads(request):
        import json
        body = json.loads(request.content)
        if request.url.path.endswith("/matches"):
            return httpx.Response(200, json={"film_id": [], "theater_id": []})
        if request.url.path.endswith("/context"):
            if body.get("showtime_id") == 999:
                return httpx.Response(422, json={"detail": "showtime_id không tồn tại"})
            return httpx.Response(200, json={"film_name": None, "theater_name": None})
        return httpx.Response(200, json=[{"id": "price:1", "title": "Standard", "text": "Suất 1: 75,000 VND.", "url": "/seat-selection/1", "kind": "live"}])
    app = create_app(settings, engine=store, cache=cache or FakeCache(), auth_transport=httpx.MockTransport(auth), read_transport=httpx.MockTransport(read or reads))
    return TestClient(app), state


HEADERS = {"Authorization": "Bearer test-token"}


@pytest.mark.parametrize("bad_map", ['{"ai":', '{"ai":42}', '["ai"]'])
def test_invalid_internal_caller_env_keeps_ai_available(monkeypatch, bad_map):
    monkeypatch.setenv("AI_DATABASE_URL", "sqlite://")
    monkeypatch.setenv("AI_REDIS_URL", "redis://localhost:6379/0")
    monkeypatch.setenv("AI_CALLER_KEY_HASHES", bad_map)
    key = "isolated-ai-caller-key-for-testing"
    headers = {"X-Service-Key": key}

    with TestClient(create_app()) as client:
        assert client.get("/health/live").status_code == 200
        assert client.get("/internal/v1/migration/state", headers=headers).status_code == 503

    monkeypatch.setenv("AI_CALLER_KEY_HASHES", json.dumps({"ai": hashlib.sha256(key.encode()).hexdigest()}))
    with TestClient(create_app()) as client:
        assert client.get("/internal/v1/migration/state", headers=headers).status_code == 200


@pytest.mark.parametrize("source_url", ["javascript:", "data:,fixture", "http://example.test/book.pdf"])
def test_knowledge_admin_rejects_invalid_urls_on_write_and_stage(ai_store, ai_settings, source_url):
    client, _ = client_for(ai_store, ai_settings, permissions=["knowledge.manage"])
    body = {"source_id": "policy", "title": "Policy", "version": "1", "source_url": "/ticket-booking",
            "effective_at": (utcnow() - timedelta(days=1)).isoformat(), "content": "Policy text."}
    with client:
        invalid = client.post("/admin/documents", headers=HEADERS, json=body | {"source_url": source_url})
        assert invalid.status_code == 422
        assert invalid.json()["detail"][0]["loc"] == ["body", "source_url"]
        current = client.post("/admin/documents", headers=HEADERS, json=body).json()
        document = body | {"expected_updated_at": current["updated_at"], "version": "2", "source_url": source_url}
        invalid_draft = client.post(f"/admin/documents/{current['id']}/revisions", headers=HEADERS,
                                    json={"document": document})
        assert invalid_draft.status_code == 422
        assert invalid_draft.json()["detail"][0]["loc"] == ["body", "document", "source_url"]


def test_knowledge_admin_rejects_invalid_stored_url_on_approval_and_publication(ai_store, ai_settings):
    from ai_service.models import KnowledgeDocument, KnowledgeRevision

    client, _ = client_for(ai_store, ai_settings, permissions=["knowledge.manage"])
    body = {"source_id": "legacy", "title": "Policy", "version": "1", "source_url": "/ticket-booking",
            "effective_at": (utcnow() - timedelta(days=1)).isoformat(), "content": "Policy text."}
    with client:
        current = client.post("/admin/documents", headers=HEADERS, json=body).json()
        stamp = {"expected_updated_at": current["updated_at"]}
        route = f"/admin/documents/{current['id']}"
        draft = client.post(f"{route}/revisions", headers=HEADERS,
                            json={"document": body | stamp | {"version": "2"}}).json()
        with Session(ai_store) as db:
            document = db.get(KnowledgeDocument, current["id"])
            revision = db.get(KnowledgeRevision, UUID(draft["id"]))
            document.source_url = "javascript:"
            revision.payload = revision.payload | {"source_url": "javascript:"}
            db.commit()
        assert client.put(f"{route}/approval", headers=HEADERS,
                          json=stamp | {"version": "1", "approved": True}).status_code == 422
        assert client.put(f"{route}/revisions/{draft['id']}/publication", headers=HEADERS,
                          json=stamp).status_code == 422
        unchanged = client.get(route, headers=HEADERS).json()
        assert unchanged["version"] == "1"
        assert unchanged["approved"] is False


@pytest.mark.parametrize(("message", "scheduled"), [
    ("Hôm nay có những phim gì", True),
    ("Phim nào có suất chiếu hôm nay?", True),
    ("Hiện đang có những phim gì đang chiếu", False),
])
def test_showing_film_list_does_not_require_selected_film(ai_store, ai_settings, monkeypatch, message, scheduled):
    from ai_service import llm

    ai_settings.llm_provider = "ollama"
    ai_settings.direct_reads_enabled = True
    monkeypatch.setattr(llm, "plan", lambda *args: pytest.fail("An explicit list request should bypass the model"))
    today = datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).date().isoformat()
    paths = []

    def reads(request):
        paths.append(request.url.path)
        if request.url.path.endswith("/candidates"):
            assert dict(request.url.params) == {"show_date": today, "evening": "false"}
            return httpx.Response(200, json=[7, 7, 8])
        payload = json.loads(request.content)
        if scheduled:
            assert payload == {"ids": [7, 8], "include_retired": False}
        else:
            assert payload["now_showing"] is True
        return httpx.Response(200, json=[{"id": 7, "title": "Phim thứ nhất"}, {"id": 8, "title": "Phim thứ hai"}])

    client, _ = client_for(ai_store, ai_settings, read=reads)
    with client:
        response = client.post("/ai/chat", headers=HEADERS, json={"message": message, "context": {"film_id": 99}})
    assert response.status_code == 200
    result = response.json()
    assert result["tool"] == "get_showing_films"
    assert result["status"] == "ok" and result["missing_fields"] == []
    assert result["context"]["film_id"] is None
    assert [item["url"] for item in result["links"]] == ["/movie/7", "/movie/8"]
    assert "Phim thứ nhất" in result["answer"] and "Phim thứ hai" in result["answer"]
    assert paths == (["/internal/v1/booking-read/candidates", "/internal/v1/films/batch"] if scheduled
                     else ["/internal/v1/films/search"])


@pytest.mark.parametrize(("message", "tool", "scheduled"), [
    ("Liệt kê phim đang chiếu", "get_showing_films", False),
    ("Liệt kê phim hôm nay", "get_showing_films", True),
    ("Liệt kê phim sắp chiếu", "get_upcoming_films", False),
])
def test_film_lists_use_legacy_origin(ai_store, ai_settings, message, tool, scheduled):
    ai_settings.direct_reads_enabled = False
    today = datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).date()
    upcoming = tool == "get_upcoming_films"
    paths = []

    def reads(request):
        assert request.url.host == httpx.URL(ai_settings.read_origin).host
        paths.append(request.url.path)
        if request.url.path == "/films/":
            assert request.url.params["now_showing"] == str(not upcoming and not scheduled).lower()
            return httpx.Response(200, json=[
                {"id": 7, "title": "Space Film", "genre": "Khoa học viễn tưởng",
                 "release_date": (today + timedelta(days=1 if upcoming else -1)).isoformat()},
                {"id": 8, "title": "Drama Film", "genre": "Drama", "release_date": today.isoformat()},
            ])
        if request.url.path == "/theaters/by-film/7":
            assert request.url.params["from_date"] == today.isoformat()
            return httpx.Response(200, json=[{"id": 3}])
        assert request.url.path == "/internal/v1/ai-read/tool"
        assert json.loads(request.content)["call"]["context"] == {
            "film_id": 7, "theater_id": 3, "show_date": today.isoformat(), "showtime_id": None,
        }
        return httpx.Response(200, json=[{"id": "showtime:4", "title": "Suất", "text": "Suất chiếu",
                                         "url": "/seat-selection/4", "kind": "live"}])

    client, _ = client_for(ai_store, ai_settings, read=reads)
    with client:
        result = client.post("/ai/chat", headers=HEADERS, json={
            "message": message, "context": {"genre": "Khoa học viễn tưởng"},
        }).json()
    assert result["tool"] == tool and result["status"] == "ok"
    assert [item["url"] for item in result["links"]] == ["/movie/7"]
    assert paths == (["/films/", "/theaters/by-film/7", "/internal/v1/ai-read/tool"] if scheduled else ["/films/"])


def test_upcoming_films_and_qualified_showtime_have_distinct_routes(ai_store, ai_settings):
    ai_settings.direct_reads_enabled = True
    paths = []

    def reads(request):
        path = request.url.path
        paths.append(path)
        if path.endswith("/matches"):
            return httpx.Response(200, json=[])
        assert path == "/internal/v1/films/search"
        assert json.loads(request.content) == {"upcoming": True, "limit": 13, "genre": ""}
        return httpx.Response(200, json=[{"id": 9, "title": "Phim sắp ra mắt"}])

    client, _ = client_for(ai_store, ai_settings, read=reads)
    with client:
        upcoming = client.post("/ai/chat", headers=HEADERS, json={"message": "Liệt kê phim sắp chiếu"}).json()
        qualified = client.post("/ai/chat", headers=HEADERS, json={"message": "Phim nào có suất chiếu lúc 20h?"}).json()
    assert upcoming["tool"] == "get_upcoming_films" and upcoming["status"] == "ok"
    assert "Các phim sắp chiếu" in upcoming["answer"]
    assert qualified["tool"] == "get_showtimes" and qualified["status"] == "needs_clarification"
    assert paths.count("/internal/v1/films/search") == 1


def test_versioned_knowledge_publication_keeps_active_source_until_publish(ai_store, ai_settings):
    client, _ = client_for(ai_store, ai_settings, permissions=["knowledge.manage"])
    first = {
        "source_id": "checkout-guide", "title": "Hướng dẫn đặt vé", "version": "1",
        "source_url": "/booking", "effective_at": (utcnow() - timedelta(days=1)).isoformat(),
        "content": "Hướng dẫn đặt vé: vào trang đặt vé rồi chọn suất chiếu.",
    }
    with client:
        response = client.post("/admin/documents", headers=HEADERS, json=first)
        assert response.status_code == 200
        doc = response.json()
        document_url = f"/admin/documents/{doc['id']}"
        approval = {"approved": True, "version": doc["version"], "expected_updated_at": doc["updated_at"]}
        response = client.put(f"{document_url}/approval", headers=HEADERS, json=approval)
        assert response.status_code == 200
        live = response.json()
        stamp = {"expected_updated_at": live["updated_at"]}
        second = first | stamp | {
            "version": "2", "content": "Hướng dẫn đặt vé: chọn ngày xem trước khi chọn suất.",
        }
        drafts = f"{document_url}/revisions"
        staged = client.post(drafts, headers=HEADERS, json={"document": second})
        assert staged.status_code == 200
        assert client.post(drafts, headers=HEADERS, json={"document": second}).status_code == 409
        assert client.post("/admin/documents", headers=HEADERS, json=second).status_code == 409
        question = {"message": "Hướng dẫn đặt vé"}
        before = client.post("/ai/chat", headers=HEADERS, json=question).json()
        assert [source["version"] for source in before["sources"]] == ["1"]
        publish = f"{drafts}/{staged.json()['id']}/publication"
        switched = client.put(publish, headers=HEADERS, json=stamp)
        assert switched.status_code == 200 and switched.json()["version"] == "2"
        current_stamp = {"expected_updated_at": switched.json()["updated_at"]}
        for version in ("1", "2"):
            overwritten = client.post("/admin/documents", headers=HEADERS,
                                      json=first | current_stamp | {"version": version, "content": "Nội dung ghi đè."})
            assert overwritten.status_code == 409
        assert client.put(publish, headers=HEADERS, json=stamp).status_code == 409
        after = client.post("/ai/chat", headers=HEADERS, json=question).json()
        assert [source["version"] for source in after["sources"]] == ["2"]
        history = client.get(drafts, headers=HEADERS).json()
        archived = next(item for item in history if item["version"] == "1")
        restored = client.put(f"{drafts}/{archived['id']}/publication", headers=HEADERS,
                              json={"expected_updated_at": switched.json()["updated_at"]})
        assert restored.status_code == 200 and restored.json()["version"] == "1"
        restored_detail = client.get(document_url, headers=HEADERS).json()
        assert [chunk["content"] for chunk in restored_detail["chunks"]] == [first["content"]]


@pytest.mark.parametrize("already_approved", [False, True])
def test_restore_keeps_inherited_graph_release(ai_store, ai_settings, monkeypatch, already_approved):
    from ai_service import main
    from ai_service.models import KnowledgeDocument

    old_release, new_release = "a" * 64, "b" * 64
    ai_settings.graph_uri = "bolt://test-graph:7687"
    ai_settings.graph_release_id = old_release
    checked = []

    class Graph:
        def __init__(self, *args):
            self.release_id = args[-1]

        def close(self):
            pass

        def revision_spans(self, release_id, document):
            checked.append((document["version"], release_id))
            return [{"block_index": 0, "page": None, "excerpt": document["blocks"][0]["text"]}]

    monkeypatch.setattr(main, "KnowledgeGraph", Graph)
    client, _ = client_for(ai_store, ai_settings, permissions=["knowledge.manage"])
    first = {
        "source_id": "graph-guide", "title": "Hướng dẫn", "version": "1", "source_url": "/booking",
        "effective_at": (utcnow() - timedelta(days=1)).isoformat(),
        "blocks": [{"text": "Chọn suất chiếu trước khi đặt vé."}],
        "provenance": {"checksum": "c" * 64},
    }
    with client:
        saved = client.post("/admin/documents", headers=HEADERS, json=first).json()
        url = f"/admin/documents/{saved['id']}"
        live = client.put(f"{url}/approval", headers=HEADERS, json={
            "approved": True, "version": "1", "expected_updated_at": saved["updated_at"],
        }).json()
        assert live["provenance"]["graph_release_id"] == old_release

    if already_approved:
        # Simulate a source approved before the service recorded the inherited release.
        with Session(ai_store) as db:
            document = db.get(KnowledgeDocument, saved["id"])
            document.provenance = {key: value for key, value in document.provenance.items()
                                   if not key.startswith("graph_release_")}
            db.commit()
    else:
        ai_settings.graph_release_id = new_release
    with client:
        stamp = {"expected_updated_at": live["updated_at"]}
        second = first | stamp | {"version": "2", "blocks": [{"text": "Chọn ngày trước khi chọn suất chiếu."}]}
        drafts = f"{url}/revisions"
        staged = client.post(drafts, headers=HEADERS, json={"document": second, "graph_release_id": new_release})
        assert staged.status_code == 200
        switched = client.put(f"{drafts}/{staged.json()['id']}/publication", headers=HEADERS, json=stamp)
        assert switched.status_code == 200
        history = client.get(drafts, headers=HEADERS).json()
        archived = next(item for item in history if item["version"] == "1")
        assert archived["graph_release_id"] == old_release
    ai_settings.graph_release_id = new_release
    with client:
        restored = client.put(f"{drafts}/{archived['id']}/publication", headers=HEADERS,
                              json={"expected_updated_at": switched.json()["updated_at"]})
        assert restored.status_code == 200
        assert restored.json()["provenance"]["graph_release_id"] == old_release
    assert checked == [("2", new_release), ("1", old_release)]


def test_policy_never_displays_unverified_excerpt_when_model_fails(ai_store, ai_settings, monkeypatch):
    from ai_service import llm
    from ai_service.schemas import AssistantPlan

    ai_settings.llm_provider = "ollama"
    monkeypatch.setattr(llm, "plan", lambda *args: AssistantPlan(intent="knowledge"))
    client, _ = client_for(ai_store, ai_settings, permissions=["knowledge.manage"])
    with client:
        doc = client.post("/admin/documents", headers=HEADERS, json={
            "source_id": "payments", "title": "Hướng dẫn thanh toán", "version": "1",
            "source_url": "/booking", "effective_at": (utcnow() - timedelta(days=1)).isoformat(),
            "content": "Người dùng thực hiện thanh toán qua giao diện của hệ thống.",
        }).json()
        approved = client.put(f"/admin/documents/{doc['id']}/approval", headers=HEADERS, json={
            "approved": True, "version": doc["version"], "expected_updated_at": doc["updated_at"],
        })
        assert approved.status_code == 200

        def unavailable(settings, question, sources, *, extractive, deadline):
            assert extractive and sources
            raise TimeoutError("Model unavailable")

        monkeypatch.setattr(llm, "grounded_reply", unavailable)
        response = client.post("/ai/chat", headers=HEADERS, json={"message": "Đổi phương thức thanh toán được không?"})
        assert response.status_code == 200
        result = response.json()
        assert result["mode"] == "grounding_unavailable"
        assert result["status"] == "no_evidence" and result["sources"] == []
        assert "qua giao diện" not in result["answer"]


def test_invented_citation_returns_controlled_no_evidence_in_chat(ai_store, ai_settings, monkeypatch):
    from ai_service import llm
    from ai_service.schemas import AssistantPlan, GroundedAnswer

    ai_settings.llm_provider = "ollama"
    monkeypatch.setattr(llm, "plan", lambda *args, **kwargs: AssistantPlan(intent="knowledge"))
    monkeypatch.setattr(llm, "structured", lambda *args, **kwargs: GroundedAnswer(
        decision="answer", clarification="",
        sentences=[{"source_id": "invented:span:99", "text": "Được đổi phương thức thanh toán."}],
    ))
    client, _ = client_for(ai_store, ai_settings, permissions=["knowledge.manage"])
    with client:
        doc = client.post("/admin/documents", headers=HEADERS, json={
            "source_id": "payments", "title": "Hướng dẫn thanh toán", "version": "1",
            "source_url": "/booking", "effective_at": (utcnow() - timedelta(days=1)).isoformat(),
            "content": "Người dùng thực hiện thanh toán qua giao diện của hệ thống.",
        }).json()
        approved = client.put(f"/admin/documents/{doc['id']}/approval", headers=HEADERS, json={
            "approved": True, "version": doc["version"], "expected_updated_at": doc["updated_at"],
        })
        assert approved.status_code == 200

        response = client.post("/ai/chat", headers=HEADERS, json={"message": "Đổi phương thức thanh toán được không?"})
        assert response.status_code == 200
        result = response.json()
        assert result["status"] == "no_evidence" and result["sources"] == []
        assert result["mode"] != "grounding_unavailable"
        assert "đủ căn cứ" in result["answer"]


@pytest.mark.parametrize('message,intent', [('Mã suất 1 còn ghế nào?', 'get_seat_availability'), ('Giá vé mã suất 1?', 'get_ticket_prices')])
def test_explicit_live_fact_request_overrides_wrong_model_tool(ai_store, ai_settings, monkeypatch, message, intent):
    from ai_service.schemas import AssistantPlan
    from ai_service import llm
    ai_settings.llm_provider = 'ollama'
    monkeypatch.setattr(llm, 'plan', lambda *args: AssistantPlan(intent='search_films'))
    client, _ = client_for(ai_store, ai_settings)
    with client:
        response = client.post('/ai/chat', headers=HEADERS, json={'message': message})
        assert response.status_code == 200
        assert response.json()['tool'] == intent


def test_planner_timeout_leaves_time_for_direct_booking(ai_store, ai_settings, monkeypatch):
    from types import SimpleNamespace
    from ai_service import chat, llm, read_client

    elapsed = 0
    monkeypatch.setattr(chat, "monotonic", lambda: elapsed)
    monkeypatch.setattr(read_client, "time", SimpleNamespace(monotonic=lambda: elapsed))
    ai_settings.llm_provider = "ollama"
    ai_settings.llm_timeout_seconds = 20
    ai_settings.direct_reads_enabled = True

    def timeout(settings, *_):
        nonlocal elapsed
        elapsed += settings.llm_timeout_seconds
        raise httpx.ReadTimeout("Simulated slow model")

    def reads(request):
        if request.url.path.endswith("/options"):
            return httpx.Response(200, json={"items": []})
        assert request.url.path.endswith("/matches")
        return httpx.Response(200, json=[])

    monkeypatch.setattr(llm, "plan", timeout)
    client, _ = client_for(ai_store, ai_settings, read=reads)
    with client:
        response = client.post("/ai/chat", headers=HEADERS, json={"message": "Ngày mai muốn xem phim hài"})
    assert response.status_code == 200
    assert response.json()["status"] == "no_results"
    assert response.json()["mode"] == "model_unavailable"


def test_knowledge_inference_shares_one_budget(ai_store, ai_settings, monkeypatch):
    from ai_service import chat, llm
    from ai_service.schemas import AssistantPlan

    elapsed = 0
    monkeypatch.setattr(chat, "monotonic", lambda: elapsed)
    monkeypatch.setattr(llm, "monotonic", lambda: elapsed)
    ai_settings.llm_provider = "ollama"
    ai_settings.llm_timeout_seconds = 20

    def plan(settings, *_):
        nonlocal elapsed
        elapsed += settings.llm_timeout_seconds
        return AssistantPlan(intent="knowledge")

    from ai_service.schemas import GroundedAnswer

    def answer(settings, *_args, **_kwargs):
        assert elapsed + settings.llm_timeout_seconds < 25
        return GroundedAnswer(decision="answer", clarification="", sentences=[
            {"source_id": "doc:1:span:0", "text": "Đoạn trích đã duyệt."},
        ])

    monkeypatch.setattr(llm, "plan", plan)
    monkeypatch.setattr(llm, "structured", answer)
    monkeypatch.setattr(chat, "retrieve_knowledge", lambda *args, **kwargs: ([
        {"id": "doc:1", "text": "Đoạn trích đã duyệt.", "kind": "document"}
    ], "disabled", []))
    client, _ = client_for(ai_store, ai_settings)
    with client:
        response = client.post("/ai/chat", headers=HEADERS, json={"message": "Thể loại điện ảnh là gì?"})
    assert response.status_code == 200
    assert response.json()["mode"] == "grounded_generation"


def test_recommendation_budget_followup_preserves_party_and_allows_topic_change(ai_store, ai_settings):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    import json
    options = []
    def reads(request):
        if request.url.path.endswith('/options'):
            options.append(json.loads(request.content))
            return httpx.Response(200, json={"items": [], "has_more": False})
        if request.url.path.endswith('/matches'):
            return httpx.Response(200, json={"film_id": [], "theater_id": []})
        return httpx.Response(200, json={"film_name": None, "theater_name": None})
    client, _ = client_for(ai_store, ai_settings, read=reads)
    with client:
        question = {"message": "Ngày mai muốn xem phim hài, hai người, dưới 250k"}
        first = client.post('/ai/chat', headers=HEADERS, json=question).json()
        assert first['missing_fields'] == ['budget_scope'] and not options
        second = client.post('/ai/chat', headers=HEADERS,
            json={"conversation_id": first['conversation_id'], "message": "Tổng cả nhóm"})
        assert second.status_code == 200 and second.json()['status'] == 'no_results'
        assert options[-1]['party_size'] == 2 and options[-1]['budget_total'] == '250000'
        assert options[-1]['show_date'] == (datetime.now(ZoneInfo('Asia/Ho_Chi_Minh')).date()+timedelta(days=1)).isoformat()
        pending = client.post('/ai/chat', headers=HEADERS, json=question).json()
        changed = client.post('/ai/chat', headers=HEADERS,
            json={"conversation_id": pending['conversation_id'], "message": "Đặt hộ hai vé"}).json()
        assert changed['status'] == 'out_of_scope' and len(options) == 1


def test_history_context_pagination_owner_and_delete(ai_store, ai_settings):
    client, state = client_for(ai_store, ai_settings)
    with client:
        assert client.get("/ai/conversations").status_code == 401
        first = client.post("/ai/chat", headers=HEADERS, json={"message": "Gia ve?"})
        assert first.status_code == 200 and first.json()["status"] == "needs_clarification"
        cid = first.json()["conversation_id"]
        second = client.post("/ai/chat", headers=HEADERS, json={"message": "Ma suat 1", "conversation_id": cid})
        assert second.status_code == 200 and "75,000" in second.json()["answer"]
        detail = client.get(f"/ai/conversations/{cid}?limit=2", headers=HEADERS).json()
        assert detail["next_before_id"] and len(detail["messages"]) == 2
        older = client.get(f"/ai/conversations/{cid}?limit=2&before_id={detail['next_before_id']}", headers=HEADERS).json()
        assert older["next_before_id"] is None and len(older["messages"]) == 2
        state["user_id"] = 2
        assert client.get("/ai/conversations", headers=HEADERS).json() == []
        assert client.get(f"/ai/conversations/{cid}", headers=HEADERS).status_code == 404
        assert client.delete(f"/ai/conversations/{cid}", headers=HEADERS).status_code == 404
        state["user_id"] = 1
        assert client.delete(f"/ai/conversations/{cid}", headers=HEADERS).status_code == 204
        assert client.post("/ai/chat", headers=HEADERS, json={"message": "Tiếp tục", "conversation_id": cid}).status_code == 404
    with Session(ai_store) as db:
        assert db.scalar(select(func.count()).select_from(AIMessage)) == 0


def test_knowledge_permissions_approval_version_and_grounded_answer(ai_store, ai_settings):
    client, state = client_for(ai_store, ai_settings)
    body = {"source_id": "hold-policy", "title": "Chính sách giữ ghế", "version": "1", "source_url": "/booking",
            "effective_at": (utcnow() - timedelta(days=1)).isoformat(), "content": "Thời gian giữ ghế là 10 phút. Giữ ghế và thanh toán trong thời gian này."}
    with client:
        assert client.post("/admin/documents", headers=HEADERS, json=body).status_code == 403
        state["permissions"] = ["knowledge.manage"]
        saved = client.post("/admin/documents", headers=HEADERS, json=body)
        assert saved.status_code == 200 and not saved.json()["approved"]
        doc = saved.json()
        assert client.get("/admin/documents", headers=HEADERS).json()["total"] == 1
        approval = {"version": doc["version"], "expected_updated_at": doc["updated_at"], "approved": True}
        approved = client.put(f"/admin/documents/{doc['id']}/approval", headers=HEADERS, json=approval)
        assert approved.status_code == 200 and approved.json()["approved"]
        answer = client.post("/ai/chat", headers=HEADERS, json={"message": "Giữ ghế bao lâu?"}).json()
        assert "10 phút" in answer["answer"] and answer["sources"][0]["kind"] == "document"
        assert client.post("/admin/documents", headers=HEADERS, json=body | {"expected_updated_at": doc["updated_at"]}).status_code == 409
        new = client.post("/admin/documents", headers=HEADERS, json=body | {"version": "2", "expected_updated_at": approved.json()["updated_at"]})
        assert new.status_code == 200 and not new.json()["approved"]
        assert client.put(f"/admin/documents/{doc['id']}/approval", headers=HEADERS, json=approval).status_code == 409


@pytest.mark.parametrize("deleted", [False, True])
def test_concurrent_turn_cannot_overwrite_or_recreate_chat(ai_store, ai_settings, monkeypatch, deleted):
    from ai_service import chat
    client, state = client_for(ai_store, ai_settings)
    with client:
        cid = client.post("/ai/chat", headers=HEADERS, json={"message": "Xin chào"}).json()["conversation_id"]
        def concurrent(*args, **kwargs):
            with Session(ai_store) as db:
                if deleted:
                    db.execute(delete(AIConversation).where(AIConversation.id == UUID(cid)))
                else:
                    # Windows clocks can return the same instant for two quick writes.
                    # Make the simulated competing revision unambiguously different.
                    db.execute(update(AIConversation).where(AIConversation.id == UUID(cid)).values(updated_at=utcnow() + timedelta(seconds=1)))
                db.commit()
            return [], "retrieval_only"
        monkeypatch.setattr(chat, "select_evidence", concurrent)
        response = client.post("/ai/chat", headers=HEADERS, json={"message": "Cách đặt vé?", "conversation_id": cid})
        assert response.status_code == 409
    with Session(ai_store) as db:
        assert db.scalar(select(func.count()).select_from(AIMessage)) == (0 if deleted else 2)


def test_freeze_rate_limit_invalid_context_and_read_outage(ai_store, ai_settings):
    ai_settings.writes_enabled = False
    cache = FakeCache()
    client, state = client_for(ai_store, ai_settings, cache=cache)
    with client:
        assert client.post("/ai/chat", headers=HEADERS, json={"message": "Xin chào"}).status_code == 503
        ai_settings.writes_enabled = True
        invalid = client.post("/ai/chat", headers=HEADERS, json={"message": "Giá vé?", "context": {"showtime_id": 999}})
        assert invalid.status_code == 422
        cache.counts["ai:rate:1"] = ai_settings.requests_per_minute
        assert client.post("/ai/chat", headers=HEADERS, json={"message": "Xin chào"}).status_code == 429
    def timeout(request):
        raise httpx.ConnectError("business connection unavailable", request=request)
    client, _ = client_for(ai_store, ai_settings, read=timeout)
    with client:
        assert client.post("/ai/chat", headers=HEADERS, json={"message": "Giá vé?"}).status_code == 503
    with Session(ai_store) as db:
        assert db.scalar(select(func.count()).select_from(AIMessage)) == 0


@pytest.mark.parametrize("ids,mode", [(["doc:1"],"model_assisted"),(["invented"],"model_unavailable")])
def test_model_can_only_select_existing_evidence_never_replace_text_or_url(ai_settings, monkeypatch, ids, mode):
    from ai_service.chat import select_evidence
    original_client = httpx.Client
    evidence = [{"id": "doc:1", "title": "Chính sách", "text": "Nội dung đã duyệt", "url": "/booking", "kind": "document"}]
    ai_settings.model_url = "http://model.test"
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"evidence_ids": ids, "answer": "Giá giả", "url": "https://evil.test"}))
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: original_client(transport=transport, **kwargs))
    selected, actual_mode = select_evidence("Câu hỏi", evidence, ai_settings)
    assert selected == evidence and actual_mode == mode


def test_failed_history_commit_cannot_leave_half_conversation(ai_store, ai_settings, monkeypatch):
    from sqlalchemy.exc import SQLAlchemyError
    cache = FakeCache()
    client, _ = client_for(ai_store, ai_settings, cache=cache)
    def fail(self):
        raise SQLAlchemyError("Injected commit failure")
    monkeypatch.setattr(Session, "commit", fail)
    with client:
        assert client.post("/ai/chat", headers=HEADERS, json={"message": "Xin chào"}).status_code == 503
    with Session(ai_store) as db:
        assert db.scalar(select(func.count()).select_from(AIConversation)) == 0
        assert db.scalar(select(func.count()).select_from(AIMessage)) == 0
    assert cache.values == {}
