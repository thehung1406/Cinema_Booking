import json

import httpx
import pytest
from pydantic import ValidationError

from ai_service.config import Settings
from ai_service.llm import structured
from ai_service.schemas import GroundedAnswer
from ai_service.schemas import AssistantPlan


@pytest.mark.parametrize('value', ['', None])
def test_planner_unspecified_scopes_use_defaults(value):
    result = AssistantPlan.model_validate({'intent': 'recommend', 'context': {
        'knowledge_scope': value, 'budget_scope': value}})
    assert result.context.knowledge_scope == 'policy'
    assert result.context.budget_scope == 'unknown'


def test_planner_rejects_unknown_scope():
    with pytest.raises(ValidationError):
        AssistantPlan.model_validate({'intent': 'recommend', 'context': {'knowledge_scope': 'invented'}})


@pytest.mark.parametrize(("base_url", "expected_url"), [
    ("", "https://api.openai.com/v1/responses"),
    ("https://llm.example.test/openai/v1/", "https://llm.example.test/openai/v1/responses"),
])
def test_openai_preserves_the_grounding_schema(monkeypatch, base_url, expected_url):
    monkeypatch.setenv("AI_LLM_PROVIDER", "openai")
    monkeypatch.setenv("AI_LLM_BASE_URL", base_url)
    monkeypatch.setenv("AI_OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("AI_OPENAI_MODEL", "gpt-4.1-mini-2025-04-14")
    settings = Settings(database_url="sqlite://", redis_url="redis://localhost/0")
    schema = GroundedAnswer.model_json_schema()
    schema["$defs"]["GroundedSentence"]["properties"]["source_id"]["enum"] = ["source-1"]
    output = json.dumps({"decision": "answer", "sentences": [{"source_id": "source-1", "text": "Câu trả lời"}], "clarification": ""})

    def respond(request):
        body = json.loads(request.content)
        assert request.url == expected_url
        assert request.headers["Authorization"] == "Bearer test-key"
        assert body["model"] == "gpt-4.1-mini-2025-04-14" and body["store"] is False
        assert body["temperature"] == 0
        assert body["text"]["format"]["schema"] == schema
        assert json.loads(body["input"]) == {"question": "Câu hỏi"}
        return httpx.Response(200, json={"status": "completed", "output": [
            {"type": "message", "content": [{"type": "output_text", "text": output}]}
        ]})

    client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: client(transport=httpx.MockTransport(respond), **kwargs))
    trace = {}
    answer = structured(settings, GroundedAnswer, "Return JSON", {"question": "Câu hỏi"}, format_schema=schema, trace=trace)
    assert answer.sentences[0].source_id == "source-1"
    assert "test-key" not in str(trace)


def test_openai_requires_an_api_key(monkeypatch):
    monkeypatch.setenv("AI_LLM_PROVIDER", "openai")
    monkeypatch.setenv("AI_OPENAI_API_KEY", " ")
    with pytest.raises(ValidationError, match="AI_OPENAI_API_KEY is required"):
        Settings(database_url="sqlite://", redis_url="redis://localhost/0")


def test_removed_local_provider_is_rejected(monkeypatch):
    monkeypatch.setenv("AI_LLM_PROVIDER", "ollama")
    with pytest.raises(ValidationError, match="llm_provider"):
        Settings(database_url="sqlite://", redis_url="redis://localhost/0")


def test_openai_rejects_a_plain_http_endpoint(monkeypatch):
    monkeypatch.setenv("AI_LLM_PROVIDER", "openai")
    monkeypatch.setenv("AI_OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("AI_LLM_BASE_URL", "http://llm.example.test/v1")
    with pytest.raises(ValidationError, match="OpenAI requires HTTPS"):
        Settings(database_url="sqlite://", redis_url="redis://localhost/0")


@pytest.mark.parametrize("intent", ["get_showing_films", "get_upcoming_films", "get_my_booking"])
def test_assistant_plan_supports_listing_and_personal_booking_intents(intent):
    plan = AssistantPlan.model_validate({"intent": intent})
    assert plan.intent == intent


def test_plan_forwards_dialogue_state_to_structured(monkeypatch):
    from datetime import date
    from ai_service import llm
    from ai_service.schemas import ToolContext

    captured = {}

    def fake_structured(settings, schema, system, payload, **kwargs):
        captured["payload"] = payload
        return AssistantPlan(intent="recommend")

    monkeypatch.setattr(llm, "structured", fake_structured)
    settings = Settings(database_url="sqlite://", redis_url="redis://localhost/0",
                        llm_provider="openai", openai_api_key="test-key")
    result = llm.plan(settings, "Đổi sang 3 người", ToolContext(), date(2026, 11, 25),
                      pending_tool="recommend", active_recommendation=True)
    assert result.intent == "recommend"
    assert captured["payload"]["pending_tool"] == "recommend"
    assert captured["payload"]["active_recommendation"] is True


@pytest.mark.parametrize('method', ['structured', 'tool_loop_step'])
@pytest.mark.parametrize('slot_wait', [0.5, 1.0])
def test_model_call_spends_only_the_budget_remaining_after_acquiring_a_slot(monkeypatch, method, slot_wait):
    from ai_service import llm

    elapsed = 0.0
    released = []
    sent = []

    class Slots:
        def release(self):
            released.append(True)

    def acquire(timeout):
        nonlocal elapsed
        assert timeout == pytest.approx(1.0)
        elapsed += slot_wait
        return Slots()

    def respond(request):
        sent.append(request.extensions['timeout']['read'])
        return httpx.Response(200, json={'status': 'completed', 'output': [{
            'type': 'message', 'content': [{'type': 'output_text', 'text': '{"intent":"knowledge"}'}],
        }]})

    client = httpx.Client
    monkeypatch.setattr(llm, 'monotonic', lambda: elapsed)
    monkeypatch.setattr(llm, '_acquire_slot', acquire)
    monkeypatch.setattr(httpx, 'Client', lambda **kwargs: client(transport=httpx.MockTransport(respond), **kwargs))
    settings = Settings(database_url='sqlite://', redis_url='redis://localhost/0', llm_timeout_seconds=1,
                        llm_provider='openai', openai_api_key='test-key')

    def invoke():
        if method == 'structured':
            return llm.structured(settings, AssistantPlan, 'Plan', {})
        return llm.tool_loop_step(settings, 'Plan', [], [], 1.0)

    if slot_wait == 1.0:
        with pytest.raises(TimeoutError):
            invoke()
        assert sent == []
    else:
        invoke()
        assert sent == [pytest.approx(0.5)]
    assert released == [True]


def test_acquire_slot_waits_for_release_and_rejects_after_timeout(monkeypatch):
    import threading
    from ai_service import llm

    slots = threading.BoundedSemaphore(2)
    monkeypatch.setattr(llm, "_OPENAI_SLOTS", slots)

    assert slots.acquire(blocking=False)
    assert slots.acquire(blocking=False)
    original_acquire = slots.acquire
    waits = []

    def acquire(*, timeout):
        waits.append(timeout)
        return original_acquire(timeout=timeout)

    monkeypatch.setattr(slots, "acquire", acquire)
    try:
        with pytest.raises(RuntimeError, match="LLM concurrency limit"):
            llm._acquire_slot(timeout=0.02)
        assert waits == [0.02]

        timer = threading.Timer(0.05, slots.release)
        timer.start()
        try:
            acquired = llm._acquire_slot(timeout=2.0)
            assert acquired is slots
            assert waits == [0.02, 1.5]
            acquired.release()
        finally:
            timer.join()
    finally:
        slots.release()


def test_plan_forwards_recent_messages_to_structured(monkeypatch):
    from datetime import date
    from ai_service import llm
    from ai_service.schemas import ToolContext

    captured = {}

    def fake_structured(settings, schema, system, payload, **kwargs):
        captured["system"] = system
        captured["payload"] = payload
        return AssistantPlan(intent="get_showtimes")

    monkeypatch.setattr(llm, "structured", fake_structured)
    settings = Settings(database_url="sqlite://", redis_url="redis://localhost/0",
                        llm_provider="openai", openai_api_key="test-key")
    recent = [{"role": "user", "content": "Tối nay có Dune không?"}, {"role": "assistant", "content": "Có ạ."}]
    result = llm.plan(settings, "Rạp Vincom thì sao?", ToolContext(), date(2026, 12, 4),
                      None, False, None, recent)
    assert result.intent == "get_showtimes"
    assert captured["payload"]["recent_messages"] == recent
    assert "recent_messages" in captured["system"]


def test_tool_loop_step_parses_parallel_calls_text_and_bad_json(monkeypatch):
    from ai_service import llm

    monkeypatch.setenv("AI_LLM_PROVIDER", "openai")
    monkeypatch.setenv("AI_OPENAI_API_KEY", "test-key")
    settings = Settings(database_url="sqlite://", redis_url="redis://localhost/0",
                        llm_base_url="https://llm.example.test/v1")

    replies = iter([
        {
            "status": "completed",
            "usage": {"input_tokens": 120, "output_tokens": 35},
            "output": [
                {"type": "function_call", "call_id": "c1", "name": "get_showtimes", "arguments": '{"film_id": 1}'},
                {"type": "function_call", "call_id": "c2", "name": "get_showtimes", "arguments": "{bad-json"},
            ],
        },
        {
            "status": "completed",
            "output": [
                {"type": "message", "content": [{"type": "output_text", "text": "Có suất 19:00."}]},
            ],
        },
    ])

    def respond(request):
        body = json.loads(request.content)
        assert body["parallel_tool_calls"] is True
        assert body["store"] is False
        return httpx.Response(200, json=next(replies))

    client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: client(transport=httpx.MockTransport(respond), **kwargs))

    turn1 = llm.tool_loop_step(settings, "instructions", [], [{"role": "user", "content": "hi"}], 10**12)
    assert len(turn1.calls) == 2
    assert turn1.calls[0].arguments == {"film_id": 1}
    assert "__parse_error__" in turn1.calls[1].arguments
    assert turn1.input_tokens == 120
    assert turn1.output_tokens == 35

    turn2 = llm.tool_loop_step(settings, "instructions", [], [{"role": "user", "content": "hi"}], 10**12)
    assert turn2.calls == []
    assert turn2.text == "Có suất 19:00."
    assert turn2.input_tokens == 0
    assert turn2.output_tokens == 0
