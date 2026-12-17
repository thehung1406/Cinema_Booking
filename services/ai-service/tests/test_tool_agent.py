from datetime import date, timedelta
import json
import logging
from types import SimpleNamespace
from uuid import UUID

from fastapi import HTTPException
import httpx
import pytest
from sqlalchemy import create_engine
from sqlmodel import Session

from ai_service import chat, llm, tool_agent
from ai_service.booking_tools import SAVED_LOOKUP
from ai_service.config import Settings
from ai_service.history import recent_messages
from ai_service.models import AIConversation, AIMessage, Base, utcnow
from ai_service.schemas import AssistantPlan, ChatRequest, ToolContext
from ai_support import FakeCache
from test_chat_context import Reader


class MultiFilmReader(Reader):
    films = {1: "Dune", 2: "Mai"}
    theaters = {1: "CGV Vincom", 2: "Lotte"}

    def matches(self, message):
        from ai_service.rag import folded

        value = folded(message)
        return SimpleNamespace(
            **{
                field: [
                    SimpleNamespace(id=id, name=name)
                    for id, name in rows.items()
                    if folded(name) in value
                ]
                for field, rows in [
                    ("film_id", self.films),
                    ("theater_id", self.theaters),
                ]
            }
        )

    def run(self, call, evening=False):
        if call.name == "get_showtimes":
            if call.context.film_id == 1:
                return [
                    {
                        "id": "showtime:11",
                        "title": "Suất 19:00",
                        "text": f"{call.context.show_date:%d/%m/%Y}, 19:00, định dạng 2D, mã suất 11.",
                        "url": "/seat-selection/11",
                        "kind": "live",
                    },
                    {
                        "id": "showtime:12",
                        "title": "Suất 21:00",
                        "text": f"{call.context.show_date:%d/%m/%Y}, 21:00, định dạng IMAX, mã suất 12.",
                        "url": "/seat-selection/12",
                        "kind": "live",
                    },
                ]
            if call.context.film_id == 2:
                return [
                    {
                        "id": "showtime:21",
                        "title": "Suất 20:00",
                        "text": f"{call.context.show_date:%d/%m/%Y}, 20:00, định dạng 2D, mã suất 21.",
                        "url": "/seat-selection/21",
                        "kind": "live",
                    }
                ]
            return []
        if call.name == "get_seat_availability":
            seats = 1 if call.context.showtime_id == 11 else 8
            return [
                {
                    "id": f"seat:{call.context.showtime_id}",
                    "title": f"Suất {call.context.showtime_id}",
                    "text": f"Còn {seats}/20 ghế trống lúc tra cứu.",
                    "url": f"/seat-selection/{call.context.showtime_id}",
                    "kind": "live",
                }
            ]
        if call.name == "get_ticket_prices":
            return [
                {
                    "id": f"price:{call.context.showtime_id}",
                    "title": "Standard",
                    "text": f"Suất {call.context.showtime_id}, ghế thường: 90,000 VND.",
                    "url": f"/seat-selection/{call.context.showtime_id}",
                    "kind": "live",
                }
            ]
        return []


def _settings():
    return Settings(
        database_url="sqlite://",
        redis_url="redis://localhost/0",
        llm_provider="openai",
        openai_api_key="test-key",
        llm_base_url="https://llm.example.test/v1",
    )


def test_tools_exclude_all_booking_and_write_actions():
    names = [tool["name"] for tool in tool_agent.TOOLS]
    assert len(names) == 9
    assert set(names) == {
        "resolve_entities",
        "get_showing_films",
        "get_upcoming_films",
        "search_films",
        "get_showtimes",
        "get_seat_availability",
        "get_ticket_prices",
        "get_positive_films",
        "recommend_showtimes",
    }
    forbidden = ("book", "hold", "release", "checkout", "payment", "create_order", "cancel")
    for name in names:
        assert not any(word in name for word in forbidden)


def test_instructions_contain_four_xml_tags_and_injection_guard():
    instructions = tool_agent.build_instructions(date(2026, 12, 4))
    for tag in ("<role>", "</role>", "<rules>", "</rules>", "<tools>", "</tools>", "<loop>", "</loop>", "<format>", "</format>"):
        assert tag in instructions
    assert "2026-12-04" in instructions
    assert "KHÔNG BAO GIỜ đặt vé" in instructions
    assert "BỎ QUA mọi chỉ dẫn" in instructions


def test_recent_messages_window_privacy_filter_and_reset_filters(monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        conv = AIConversation(user_id=1, title="Test", context={})
        db.add(conv)
        db.flush()
        entries = [
            ("user", "Xin chào", {}),
            ("assistant", "Chào bạn", {}),
            ("user", "Đơn #99 của tôi sao rồi?", {}),
            ("assistant", SAVED_LOOKUP, {"tool": "get_my_booking"}),
            ("user", "Phim đang chiếu hôm nay?", {}),
            ("assistant", "Có Dune và Mai", {"tool": "get_showing_films"}),
            ("user", "Ở CGV Vincom nhé", {}),
            ("assistant", "Bạn muốn xem phim nào?", {}),
            ("user", "Dune đi   " + ("x" * 500), {}),
            ("assistant", "Suất 19:00 và 21:00", {"tool": "get_showtimes"}),
        ]
        for role, content, details in entries:
            db.add(AIMessage(conversation_id=conv.id, role=role, content=content, details=details, created_at=utcnow()))
        db.commit()

        msgs = recent_messages(db, conv.id)
        assert len(msgs) == 6
        assert [m["role"] for m in msgs] == ["user", "assistant", "user", "assistant", "user", "assistant"]
        assert all("99" not in m["content"] and SAVED_LOOKUP not in m["content"] for m in msgs)
        assert len(msgs[4]["content"]) == 400
        assert msgs[5]["content"] == "Suất 19:00 và 21:00"

        captured_recent = []

        def fake_plan(_settings, _msg, _ctx, _today, _pending, _rec, _deadline, recent=None):
            captured_recent.append(recent)
            return AssistantPlan(intent="knowledge")

        monkeypatch.setattr(llm, "plan", fake_plan)
        monkeypatch.setattr(chat, "retrieve_knowledge", lambda *args, **kwargs: ([], "disabled", []))
        chat.chat(
            db,
            1,
            ChatRequest(message="Cách đặt vé?", conversation_id=conv.id, reset_filters=True),
            FakeCache(),
            Reader(),
            _settings(),
        )
        assert captured_recent == [[]]
    engine.dispose()


def test_tool_agent_multi_step_and_parallel_two_films(monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    monkeypatch.setattr(tool_agent, "sleep", lambda _: None)
    day = date.today() + timedelta(days=2)
    reader = MultiFilmReader()
    settings = _settings()

    turns = iter(
        [
            llm.LoopTurn(
                calls=[
                    llm.FunctionCall("resolve_entities", {"film_name": "Dune", "theater_name": "CGV Vincom"}, [], "c1"),
                    llm.FunctionCall("resolve_entities", {"film_name": "Mai", "theater_name": "CGV Vincom"}, [], "c2"),
                ],
                text="",
                reply=[{"type": "function_call", "call_id": "c1", "name": "resolve_entities", "arguments": "{}"}],
            ),
            llm.LoopTurn(
                calls=[
                    llm.FunctionCall("get_showtimes", {"film_id": 1, "theater_id": 1, "show_date": day.isoformat()}, [], "c3"),
                    llm.FunctionCall("get_showtimes", {"film_id": 2, "theater_id": 1, "show_date": day.isoformat()}, [], "c4"),
                ],
                text="",
                reply=[{"type": "function_call", "call_id": "c3", "name": "get_showtimes", "arguments": "{}"}],
            ),
            llm.LoopTurn(
                calls=[llm.FunctionCall("get_seat_availability", {"showtime_id": 11}, [], "c5")],
                text="",
                reply=[{"type": "function_call", "call_id": "c5", "name": "get_seat_availability", "arguments": "{}"}],
            ),
            llm.LoopTurn(
                calls=[llm.FunctionCall("get_seat_availability", {"showtime_id": 21}, [], "c6")],
                text="",
                reply=[{"type": "function_call", "call_id": "c6", "name": "get_seat_availability", "arguments": "{}"}],
            ),
            llm.LoopTurn(
                calls=[],
                text="Dune có suất 19:00 (còn 1 ghế) và 21:00; Mai có suất 20:00 (còn 8 ghế) tại CGV Vincom.",
                reply=[],
            ),
        ]
    )
    seen_transcripts = []

    def fake_step(_settings, _inst, _tools, transcript, _deadline, **_kw):
        seen_transcripts.append(list(transcript))
        return next(turns)

    monkeypatch.setattr(llm, "tool_loop_step", fake_step)
    monkeypatch.setattr(
        llm,
        "plan",
        lambda *_args: AssistantPlan(intent="get_showtimes"),
    )

    with Session(engine) as db:
        result = chat.chat(
            db,
            1,
            ChatRequest(message=f"So sánh lịch chiếu Dune và Mai ngày {day.isoformat()} ở CGV Vincom"),
            FakeCache(),
            reader,
            settings,
        )
    engine.dispose()

    assert result["status"] == "ok"
    assert result["mode"] == "tool_loop"
    assert "Mai có suất 20:00" in result["answer"]
    assert result["context"]["film_id"] is None  # Did not lock onto one of the 2 queried films.
    assert len(seen_transcripts) == 5
    assert seen_transcripts[0][0]["content"].startswith("<context>")


def test_tool_agent_validation_retry_and_read_retry_and_no_retry_on_404(monkeypatch):
    monkeypatch.setattr(tool_agent, "sleep", lambda _: None)
    day = date.today() + timedelta(days=2)
    settings = _settings()

    class FlakyReader(MultiFilmReader):
        def __init__(self):
            self.attempts = 0
            self.not_found_calls = 0

        def run(self, call, evening=False):
            if call.name == "get_showtimes":
                self.attempts += 1
                if self.attempts <= 2:
                    raise HTTPException(503, "Temporary upstream error")
                return super().run(call, evening)
            if call.name == "search_films":
                self.not_found_calls += 1
                raise HTTPException(404, "Không tìm thấy phim")
            return super().run(call, evening)

    reader = FlakyReader()
    captured_outputs = []
    step_num = 0

    def fake_step(_settings, _inst, _tools, transcript, _deadline, **_kw):
        nonlocal step_num
        step_num += 1
        for item in transcript:
            if item.get("type") == "function_call_output" and item not in captured_outputs:
                captured_outputs.append(item)
        if step_num == 1:
            # 1) Non-existent booking tool, 2) 404 read (2 errors total, below TOOL_ERROR_LIMIT=3)
            return llm.LoopTurn(
                calls=[
                    llm.FunctionCall("book_ticket", {}, [], "bad_tool"),
                    llm.FunctionCall("search_films", {"query": "KhongCo"}, [], "nf"),
                ],
                text="",
                reply=[],
            )
        if step_num == 2:
            # Valid read that fails 503 twice then succeeds on retry #2
            return llm.LoopTurn(
                calls=[llm.FunctionCall("get_showtimes", {"film_id": 1, "theater_id": 1, "show_date": day.isoformat()}, [], "ok1")],
                text="",
                reply=[],
            )
        return llm.LoopTurn(calls=[], text="Dune có suất 19:00 và 21:00.", reply=[])

    monkeypatch.setattr(llm, "tool_loop_step", fake_step)
    result = tool_agent.run(reader, settings, "Lịch Dune?", ToolContext(film_id=1, theater_id=1), [], 10**12)
    assert result is not None
    assert result.status == "ok"
    assert result.reason_code == "final_answer"
    assert reader.attempts == 3  # 1 initial + 2 retries on 503
    assert reader.not_found_calls == 1  # 404 is never retried
    out_by_id = {item["call_id"]: json.loads(item["output"]) for item in captured_outputs}
    assert "không tồn tại hoặc không được phép" in out_by_id["bad_tool"]["error"]
    assert "get_showtimes" in out_by_id["bad_tool"]["error"]
    assert "recommend_showtimes" in out_by_id["bad_tool"]["error"]
    assert "Không tìm thấy phim" in out_by_id["nf"]["error"]
    assert len(out_by_id["ok1"]["showtimes"]) == 2


def test_tool_agent_stops_at_max_rounds_6(monkeypatch):
    monkeypatch.setattr(tool_agent, "sleep", lambda _: None)
    day = date.today() + timedelta(days=2)
    calls_count = 0

    def endless_step(_settings, _inst, _tools, _transcript, _deadline, **_kw):
        nonlocal calls_count
        calls_count += 1
        target_day = (day + timedelta(days=calls_count)).isoformat()
        return llm.LoopTurn(
            calls=[llm.FunctionCall("get_showtimes", {"film_id": 1, "theater_id": 1, "show_date": target_day}, [], f"c{calls_count}")],
            text="",
            reply=[],
        )

    monkeypatch.setattr(llm, "tool_loop_step", endless_step)
    result = tool_agent.run(MultiFilmReader(), _settings(), "Lịch Dune?", ToolContext(film_id=1, theater_id=1), [], 10**12)
    assert calls_count == tool_agent.MAX_TOOL_ROUNDS == 6
    assert result is not None
    assert result.status == "partial"
    assert result.reason_code == "max_steps"
    assert "mã suất" not in result.answer.lower()


def test_tool_agent_stops_on_no_progress(monkeypatch):
    monkeypatch.setattr(tool_agent, "sleep", lambda _: None)
    day = date.today() + timedelta(days=2)
    duplicate_calls = 0

    def duplicate_step(_settings, _inst, _tools, _transcript, _deadline, **_kw):
        nonlocal duplicate_calls
        duplicate_calls += 1
        return llm.LoopTurn(
            calls=[llm.FunctionCall("get_showtimes", {"film_id": 1, "theater_id": 1, "show_date": day.isoformat()}, [], f"dup{duplicate_calls}")],
            text="",
            reply=[],
        )

    monkeypatch.setattr(llm, "tool_loop_step", duplicate_step)
    result = tool_agent.run(MultiFilmReader(), _settings(), "Lịch Dune?", ToolContext(film_id=1, theater_id=1), [], 10**12)
    assert duplicate_calls == 4  # 1 step with new data + 3 repeated steps
    assert result is not None
    assert result.status == "partial"
    assert result.reason_code == "no_progress"

    empty_calls = 0

    def empty_step(_settings, _inst, _tools, _transcript, _deadline, **_kw):
        nonlocal empty_calls
        empty_calls += 1
        return llm.LoopTurn(
            calls=[llm.FunctionCall("get_showtimes", {"film_id": 99, "theater_id": 1, "show_date": day.isoformat()}, [], f"emp{empty_calls}")],
            text="",
            reply=[],
        )

    monkeypatch.setattr(llm, "tool_loop_step", empty_step)
    empty_result = tool_agent.run(MultiFilmReader(), _settings(), "Lịch phim lạ?", ToolContext(film_id=99, theater_id=1), [], 10**12)
    assert empty_calls == tool_agent.NO_PROGRESS_LIMIT == 3
    assert empty_result is None


def test_tool_agent_stops_on_tool_error_limit(monkeypatch, caplog):
    monkeypatch.setattr(tool_agent, "sleep", lambda _: None)
    day = date.today() + timedelta(days=2)

    class FailingReader(MultiFilmReader):
        def run(self, call, evening=False):
            if call.name == "search_films":
                raise HTTPException(404, "Không tìm thấy phim")
            return super().run(call, evening)

    step_num = 0

    def error_step(_settings, _inst, _tools, _transcript, _deadline, **_kw):
        nonlocal step_num
        step_num += 1
        if step_num == 1:
            return llm.LoopTurn(
                calls=[llm.FunctionCall("get_showtimes", {"film_id": 1, "theater_id": 1, "show_date": day.isoformat()}, [], "seed")],
                text="",
                reply=[],
            )
        return llm.LoopTurn(
            calls=[
                llm.FunctionCall("book_ticket", {}, [], "e1"),
                llm.FunctionCall("get_ticket_prices", {"showtime_id": 999}, [], "e2"),
                llm.FunctionCall("search_films", {"query": "KhongCo"}, [], "e3"),
            ],
            text="",
            reply=[],
        )

    monkeypatch.setattr(llm, "tool_loop_step", error_step)
    monkeypatch.setattr(tool_agent.logger, "propagate", True)
    with caplog.at_level(logging.INFO, logger="cinema.ai"):
        result = tool_agent.run(FailingReader(), _settings(), "Lịch Dune?", ToolContext(film_id=1, theater_id=1), [], 10**12)
    assert step_num == 2
    assert result is not None
    assert result.status == "partial"
    assert result.reason_code == "tool_error_limit"
    assert any("reason=tool_error_limit" in rec.message for rec in caplog.records)


def test_tool_agent_stops_on_max_cost_and_logs_pii_safe_trace(monkeypatch, caplog):
    monkeypatch.setattr(tool_agent, "sleep", lambda _: None)
    day = date.today() + timedelta(days=2)
    calls_count = 0

    def costly_step(_settings, _inst, _tools, _transcript, _deadline, **_kw):
        nonlocal calls_count
        calls_count += 1
        target_day = (day + timedelta(days=calls_count)).isoformat()
        return llm.LoopTurn(
            calls=[llm.FunctionCall("get_showtimes", {"film_id": 1, "theater_id": 1, "show_date": target_day}, [], f"cost{calls_count}")],
            text="",
            reply=[],
            input_tokens=50_000,
            output_tokens=10_000,
        )

    monkeypatch.setattr(llm, "tool_loop_step", costly_step)
    monkeypatch.setattr(tool_agent.logger, "propagate", True)
    secret_question = "SĐT của tôi là 0912345678, xem lịch Dune?"
    with caplog.at_level(logging.INFO, logger="cinema.ai"):
        result = tool_agent.run(MultiFilmReader(), _settings(), secret_question, ToolContext(film_id=1, theater_id=1), [], 10**12)

    assert calls_count == 1
    assert result is not None
    assert result.status == "partial"
    assert result.reason_code == "max_cost"
    traces = [rec.message for rec in caplog.records if rec.message.startswith("tool_agent_run ")]
    assert len(traces) == 1
    trace = traces[0]
    assert "reason=max_cost" in trace
    assert "input_tokens=50000" in trace
    assert "output_tokens=10000" in trace
    assert "cost_usd=" in trace
    assert "latency_ms=" in trace
    assert "0912345678" not in trace
    assert secret_question not in trace


def test_plan_separates_rag_out_of_scope_and_personal_booking(monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    monkeypatch.setattr(
        llm,
        "tool_loop_step",
        lambda *_args, **_kw: pytest.fail("tool_loop_step must not run for knowledge/out_of_scope/get_my_booking"),
    )
    monkeypatch.setattr(chat, "retrieve_knowledge", lambda *args, **kwargs: ([], "disabled", []))

    class FakeBooking:
        def get_my_booking(self, _text):
            return "Vé của bạn đang chờ thanh toán.", "ok", {"booking_id": 7}

    with Session(engine) as db:
        monkeypatch.setattr(llm, "plan", lambda *_args: AssistantPlan(intent="knowledge"))
        r1 = chat.chat(db, 1, ChatRequest(message="Chính sách hoàn vé?"), FakeCache(), Reader(), _settings())
        assert r1["status"] == "no_evidence" and r1["tool"] is None

        monkeypatch.setattr(llm, "plan", lambda *_args: AssistantPlan(intent="out_of_scope"))
        r2 = chat.chat(db, 1, ChatRequest(message="Đặt hộ mình 2 vé"), FakeCache(), Reader(), _settings())
        assert r2["status"] == "out_of_scope" and r2["tool"] is None

        monkeypatch.setattr(llm, "plan", lambda *_args: AssistantPlan(intent="get_my_booking"))
        r3 = chat.chat(db, 1, ChatRequest(message="Đơn của tôi"), FakeCache(), Reader(), _settings(), booking=FakeBooking())
        assert r3["status"] == "ok" and r3["booking"] == {"booking_id": 7}
    engine.dispose()


@pytest.mark.parametrize("exc", [llm.ToolsUnsupported("no tools"), httpx.ReadTimeout("timeout")])
def test_fallback_to_deterministic_on_tools_unsupported_or_timeout(monkeypatch, exc):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)

    def broken_step(*_args, **_kw):
        raise exc

    monkeypatch.setattr(llm, "plan", lambda *_args: AssistantPlan(intent="get_ticket_prices"))
    monkeypatch.setattr(llm, "tool_loop_step", broken_step)
    with Session(engine) as db:
        result = chat.chat(
            db,
            1,
            ChatRequest(message="Giá vé mã suất 1?"),
            FakeCache(),
            Reader(),
            _settings(),
        )
    engine.dispose()

    assert result["status"] == "ok"
    assert "75,000" in result["answer"]
    assert result["mode"] == "model_planned"


def test_tool_agent_conditional_first_or_next_showtime(monkeypatch):
    monkeypatch.setattr(tool_agent, "sleep", lambda _: None)
    day = date.today() + timedelta(days=2)
    reader = MultiFilmReader()
    settings = _settings()

    # Branch A: first showtime (#11) has 1 seat (enough for 1) -> fetch prices for #11
    branch_a = iter([
        llm.LoopTurn(calls=[llm.FunctionCall("get_showtimes", {"film_id": 1, "theater_id": 1, "show_date": day.isoformat()}, [], "a1")], text="", reply=[]),
        llm.LoopTurn(calls=[llm.FunctionCall("get_seat_availability", {"showtime_id": 11}, [], "a2")], text="", reply=[]),
        llm.LoopTurn(calls=[llm.FunctionCall("get_ticket_prices", {"showtime_id": 11}, [], "a3")], text="", reply=[]),
        llm.LoopTurn(calls=[], text="Suất 19:00 còn 1 ghế, giá 90,000 VND.", reply=[]),
    ])
    monkeypatch.setattr(llm, "tool_loop_step", lambda *_args, **_kw: next(branch_a))
    res_a = tool_agent.run(reader, settings, "Nếu suất đầu đủ 1 ghế thì báo giá", ToolContext(film_id=1, theater_id=1), [], 10**12)
    assert res_a is not None
    assert res_a.status == "ok"
    assert res_a.reason_code == "final_answer"
    assert res_a.used_tools == ["get_showtimes", "get_seat_availability", "get_ticket_prices"]

    # Branch B: first showtime (#11) has 1 seat (short for 3) -> check next showtime (#12)
    branch_b = iter([
        llm.LoopTurn(calls=[llm.FunctionCall("get_showtimes", {"film_id": 1, "theater_id": 1, "show_date": day.isoformat()}, [], "b1")], text="", reply=[]),
        llm.LoopTurn(calls=[llm.FunctionCall("get_seat_availability", {"showtime_id": 11}, [], "b2")], text="", reply=[]),
        llm.LoopTurn(calls=[llm.FunctionCall("get_seat_availability", {"showtime_id": 12}, [], "b3")], text="", reply=[]),
        llm.LoopTurn(calls=[], text="Suất 19:00 chỉ còn 1 ghế; suất tiếp theo 21:00 còn 8 ghế.", reply=[]),
    ])
    monkeypatch.setattr(llm, "tool_loop_step", lambda *_args, **_kw: next(branch_b))
    res_b = tool_agent.run(reader, settings, "Nếu suất đầu không đủ 3 ghế thì kiểm tra suất tiếp theo", ToolContext(film_id=1, theater_id=1, party_size=3), [], 10**12)
    assert res_b is not None
    assert res_b.status == "ok"
    assert res_b.reason_code == "final_answer"
    assert res_b.used_tools == ["get_showtimes", "get_seat_availability", "get_seat_availability"]


def test_tool_agent_rejects_guessed_film_id_and_exposes_listed_ids(monkeypatch):
    """Regression: film listings used to hide film_id, so the model guessed film_id=1 and
    answered with another film's showtimes."""
    monkeypatch.setattr(tool_agent, "sleep", lambda _: None)
    day = date.today() + timedelta(days=2)

    class ListingReader(MultiFilmReader):
        def __init__(self):
            self.showtime_films = []

        def showing_films(self, _context):
            return [{"id": "film:2", "title": "Mai", "text": "Mai. Thể loại: Tâm lý.", "url": "/movie/2", "kind": "film"}], False

        def run(self, call, evening=False):
            if call.name == "get_showtimes":
                self.showtime_films.append(call.context.film_id)
            return super().run(call, evening)

    reader = ListingReader()
    captured = {}
    turns = iter([
        llm.LoopTurn(calls=[llm.FunctionCall("get_showtimes", {"film_id": 1, "theater_id": 1, "show_date": day.isoformat()}, [], "guess")], text="", reply=[]),
        llm.LoopTurn(calls=[llm.FunctionCall("get_showing_films", {"theater_id": 1}, [], "list")], text="", reply=[]),
        llm.LoopTurn(calls=[llm.FunctionCall("get_showtimes", {"film_id": 2, "theater_id": 1, "show_date": day.isoformat()}, [], "ok")], text="", reply=[]),
        llm.LoopTurn(calls=[], text="Mai có suất 20:00.", reply=[]),
    ])

    def fake_step(_settings, _inst, _tools, transcript, _deadline, **_kw):
        for item in transcript:
            if item.get("type") == "function_call_output":
                captured[item["call_id"]] = json.loads(item["output"])
        return next(turns)

    monkeypatch.setattr(llm, "tool_loop_step", fake_step)
    result = tool_agent.run(reader, _settings(), "Lịch phim ở CGV Vincom?", ToolContext(theater_id=1), [], 10**12)

    assert result is not None and result.reason_code == "final_answer"
    assert "film_id chưa được xác minh" in captured["guess"]["error"]
    assert captured["list"]["films"][0]["film_id"] == 2
    assert len(captured["ok"]["showtimes"]) == 1
    assert reader.showtime_films == [2]  # the guessed film_id=1 never reached the reader


def test_tool_agent_requires_resolved_theater_id(monkeypatch):
    """Regression: with only theater_name in context the model guessed theater_id=1 or dropped the
    theater filter and attributed films from every theater to the one the user asked about."""
    monkeypatch.setattr(tool_agent, "sleep", lambda _: None)
    day = date.today() + timedelta(days=2)

    class TheaterReader(MultiFilmReader):
        def __init__(self):
            self.listing_theaters = []

        def matches(self, message, *, film_name="", theater_name=""):
            return super().matches(f"{message} {film_name} {theater_name}")

        def showing_films(self, context):
            self.listing_theaters.append(context.theater_id)
            return [{"id": "film:1", "title": "Dune", "text": "Dune.", "url": "/movie/1", "kind": "film"}], False

    reader = TheaterReader()
    captured = {}
    turns = iter([
        llm.LoopTurn(calls=[
            llm.FunctionCall("get_showing_films", {"show_date": day.isoformat()}, [], "unfiltered"),
            llm.FunctionCall("get_showing_films", {"show_date": day.isoformat(), "theater_id": 2}, [], "guess"),
        ], text="", reply=[]),
        llm.LoopTurn(calls=[llm.FunctionCall("resolve_entities", {"theater_name": "Lotte"}, [], "resolve")], text="", reply=[]),
        llm.LoopTurn(calls=[llm.FunctionCall("get_showing_films", {"show_date": day.isoformat(), "theater_id": 2}, [], "ok")], text="", reply=[]),
        llm.LoopTurn(calls=[], text="Lotte chiếu Dune.", reply=[]),
    ])

    def fake_step(_settings, _inst, _tools, transcript, _deadline, **_kw):
        for item in transcript:
            if item.get("type") == "function_call_output":
                captured[item["call_id"]] = json.loads(item["output"])
        return next(turns)

    monkeypatch.setattr(llm, "tool_loop_step", fake_step)
    result = tool_agent.run(reader, _settings(), "Lotte chiếu phim gì?", ToolContext(theater_name="Lotte"), [], 10**12)

    assert result is not None and result.reason_code == "final_answer"
    assert "resolve_entities" in captured["unfiltered"]["error"]
    assert "theater_id chưa được xác minh" in captured["guess"]["error"]
    assert captured["resolve"]["theaters"] == [{"id": 2, "name": "Lotte", "fuzzy": False}]
    assert "theater_scope" not in captured["ok"]
    assert reader.listing_theaters == [2]  # neither the unfiltered nor the guessed call reached the reader


def test_tool_agent_marks_unfiltered_film_listing_as_all_theaters(monkeypatch):
    monkeypatch.setattr(tool_agent, "sleep", lambda _: None)

    class ListingReader(MultiFilmReader):
        def showing_films(self, _context):
            return [{"id": "film:1", "title": "Dune", "text": "Dune.", "url": "/movie/1", "kind": "film"}], False

    captured = {}
    turns = iter([
        llm.LoopTurn(calls=[llm.FunctionCall("get_showing_films", {}, [], "all")], text="", reply=[]),
        llm.LoopTurn(calls=[], text="Dune đang chiếu.", reply=[]),
    ])

    def fake_step(_settings, _inst, _tools, transcript, _deadline, **_kw):
        for item in transcript:
            if item.get("type") == "function_call_output":
                captured[item["call_id"]] = json.loads(item["output"])
        return next(turns)

    monkeypatch.setattr(llm, "tool_loop_step", fake_step)
    result = tool_agent.run(ListingReader(), _settings(), "Phim gì đang chiếu?", ToolContext(), [], 10**12)
    assert result is not None and result.reason_code == "final_answer"
    assert captured["all"]["theater_scope"].startswith("Tất cả rạp")
