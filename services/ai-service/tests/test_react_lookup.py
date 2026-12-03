import json
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest

from ai_service import llm, react_lookup
from ai_service.rag import folded
from ai_service.react_lookup import applies
from test_chat_booking import HEADERS, client_factory  # noqa: F401


def test_react_handles_the_supported_conditions_in_their_requested_order():
    assert applies(folded("Nếu suất đầu còn đủ hai ghế thì báo giá từng loại. Nếu không đủ thì kiểm tra suất tiếp theo."))
    assert not applies(folded("Nếu suất đầu không đủ hai ghế thì báo giá. Nếu đủ thì kiểm tra suất tiếp theo."))


@pytest.mark.parametrize(("condition", "available", "scenario", "last_action", "last_id"), [
    ("còn đủ", 2, "valid", "get_ticket_prices", 11),
    ("còn đủ", 1, "valid", "get_seat_availability", 12),
    ("có đủ", 2, "valid", "get_ticket_prices", 11),
    ("có đủ", 1, "valid", "get_seat_availability", 12),
    ("còn đủ", 1, "unknown", "create_booking", 12),
    ("còn đủ", 1, "out_of_scope", "get_seat_availability", 998),
    ("còn đủ", 1, "repeat", "get_seat_availability", 11),
    ("còn đủ", 1, "no_next", "", 0),
    ("còn đủ", 1, "timeout", "", 0),
    ("còn đủ", 1, "unavailable", "", 0),
])
@pytest.mark.parametrize("json_fallback", [None, "rejected", "no_call", "late_rejection"])
def test_tool_observation_drives_the_next_action(client_factory, monkeypatch, condition, available, scenario, last_action, last_id, json_fallback):
    day = (date.today() + timedelta(days=3)).isoformat()
    actions = []
    native_attempts = 0

    def owner(request):
        path = request.url.path
        if path.endswith("/matches"):
            return httpx.Response(200, json={"film_id": [{"id": 1, "name": "Phim X"}], "theater_id": [{"id": 2, "name": "Rạp Y"}]})
        if path.endswith("/context"):
            return httpx.Response(200, json={"film_name": "Phim X", "theater_name": "Rạp Y"})
        if path.endswith("/available-count"):
            show_id = int(path.split("/")[-2])
            actions.append(("get_seat_availability", show_id))
            return httpx.Response(200, json={"showtime_id": show_id, "available_seats": available if show_id == 11 else 5})
        call = json.loads(request.content)["call"]
        actions.append((call["name"], call["context"]["showtime_id"]))
        if call["name"] == "get_showtimes":
            showtimes = [(11, "20:00")] if scenario == "no_next" else [(11, "20:00"), (12, "21:30")]
            return httpx.Response(200, json=[
                {"id": f"showtime:{id}", "title": f"Suất {clock}", "text": f"01/12/2030, {clock}, định dạng 2D, mã suất {id}.",
                 "url": f"/seat-selection/{id}", "kind": "live"} for id, clock in showtimes
            ])
        assert call["name"] == "get_ticket_prices"
        return httpx.Response(200, json=[{"id": "price:1", "title": "Ghế thường", "text": "Suất 11, ghế thường: 90,000 VND.", "url": "/seat-selection/11", "kind": "live"}])

    def model(request):
        nonlocal native_attempts
        assert request.url.path == "/v1/responses"
        assert request.headers["Authorization"] == "Bearer fixture-token"
        body = json.loads(request.content)
        if body.get("text", {}).get("format", {}).get("name") == "AssistantPlan":
            plan_json = json.dumps({"intent": "react_lookup", "context": {"party_size": 2}})
            return httpx.Response(200, json={"status": "completed", "output": [{"type": "message", "content": [{"type": "output_text", "text": plan_json}]}]})
        use_json = "tools" not in body
        if use_json:
            assert json_fallback
            observations = [entry["result"] for entry in json.loads(body["input"])["observations"]]
        else:
            native_attempts += 1
            assert body["store"] is False and body["parallel_tool_calls"] is False
            results = [item for item in body["input"] if item.get("type") == "function_call_output"]
            assert [item["call_id"] for item in results] == [f"call_{i}" for i in range(len(results))]
            observations = [json.loads(item["output"]) for item in results]
            assert {tool["name"] for tool in body["tools"]} == {"get_showtimes", "get_seat_availability", "get_ticket_prices"}
            if json_fallback == "rejected" or (json_fallback == "late_rejection" and observations):
                return httpx.Response(400, json={"error": "This model does not support tools"})
            if json_fallback == "no_call":
                return httpx.Response(200, json={"status": "completed", "output": []})
        step = len(observations)
        if step == 0:
            if scenario == "unavailable":
                return httpx.Response(503)
            name, args = "get_showtimes", {}
        elif step == 1:
            assert observations[-1]["showtimes"][0]["showtime_id"] == 11
            name, args = "get_seat_availability", {"showtime_id": 11}
        else:
            count = observations[-1]["available_seats"]
            assert count == available
            if scenario == "timeout":
                raise httpx.ReadTimeout("fixture timeout", request=request)
            name, args = last_action, {"showtime_id": last_id}
        if use_json:
            decision = json.dumps({"name": name, "showtime_id": args.get("showtime_id")})
            return httpx.Response(200, json={"status": "completed", "output": [{"type": "message", "content": [{"type": "output_text", "text": decision}]}]})
        return httpx.Response(200, json={"status": "completed", "output": [{"type": "function_call", "name": name, "arguments": json.dumps(args), "call_id": f"call_{step}"}]})

    with client_factory(owner, llm_provider="openai", openai_api_key="fixture-token", react_lookup_enabled=True) as client:
        http_client = httpx.Client
        monkeypatch.setattr(llm.httpx, "Client", lambda **kwargs: http_client(transport=httpx.MockTransport(model), **kwargs))
        response = client.post("/ai/chat", headers=HEADERS, json={"message": f"Tìm các suất của phim X tại rạp Y ngày {day}. Nếu suất đầu {condition} hai ghế thì báo giá từng loại. Nếu không đủ thì kiểm tra suất tiếp theo."})
    assert response.status_code == 200, response.text
    if json_fallback:
        assert native_attempts == (2 if json_fallback == "late_rejection" and scenario != "unavailable" else 1)
    data = response.json()
    answer = data["answer"]
    assert all(raw_id not in answer.lower() for raw_id in ("#11", "#12", "suất 11", "suất 12", "mã suất"))
    if scenario == "unavailable":
        assert data["mode"] == "react_fallback" and data["status"] == "partial"
        assert "20:00" in answer and "21:30" in answer
        assert actions == [("get_showtimes", None)]
        return
    assert data["mode"] == "react_lookup"
    assert f"Suất đầu (20:00) còn {available} ghế trống" in answer
    assert data["links"][0]["url"] == "/seat-selection/11"
    if scenario == "valid":
        assert data["status"] == "ok"
        assert ("Ghế thường: 90,000 VND." if available == 2 else "Suất tiếp theo (21:30) còn 5 ghế trống") in answer
        assert actions == [("get_showtimes", None), ("get_seat_availability", 11), (last_action, last_id)]
    else:
        assert data["status"] == ("ok" if scenario == "no_next" else "partial")
        assert "còn 1 ghế" in data["answer"]
        assert actions == [("get_showtimes", None), ("get_seat_availability", 11)]



@pytest.mark.parametrize(("window", "start_after"), [("sau 20h", "20:00:00"), ("", "18:00:00")])
def test_react_looks_up_first_show_after_tomorrows_start_time(client_factory, monkeypatch, window, start_after):
    tomorrow = (datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).date() + timedelta(days=1)).isoformat()
    observations = []

    def show(identifier,clock):
        return dict(showtime_id=identifier,film_id=1,format_id=1,
            film=dict(id=1,title='Phim X',catalog_version=1,format_ids=[1],format_name='2D'),
            theater=dict(id=2,name='Rạp Y',address='Test',city='Test'),
            room=dict(id=1,theater_id=2,name='Room',capacity=1,status='ACTIVE'),
            show_date=tomorrow,start_time=clock,end_time='23:30:00',
            status='ACTIVE',is_open=True,seat_count=1,
            seats=[dict(id=1,seat_name='A1',seat_type_id=1,seat_type='Ghế thường',price='90000.00',status='ACTIVE')])

    def owner(request):
        path = request.url.path
        if path == "/internal/v1/films/matches":
            return httpx.Response(200, json=[{"id": 1, "name": "Phim X"}])
        if path == "/internal/v1/theaters/matches":
            return httpx.Response(200, json=[{"id": 2, "name": "Rạp Y"}])
        if path == "/internal/v1/films/batch":
            return httpx.Response(200, json=[{"id": 1, "title": "Phim X"}])
        if path == "/theaters/2":
            return httpx.Response(200, json={"id": 2, "name": "Rạp Y"})
        if path == "/internal/v1/booking-read/context":
            return httpx.Response(200, json={"valid": True})
        if path == "/seats/showtime/11/available-count":
            observations.append("checked seats")
            return httpx.Response(200, json={"showtime_id": 11, "available_seats": 2})
        if path == '/internal/v1/sales':
            assert request.url.params['show_date'] == tomorrow
            assert request.url.params['start_after'] == start_after
            observations.append("read showtimes")
            earlier = "19:30:00" if window else "17:30:00"
            shows = [(10, earlier), (11, "20:15:00"), (12, "21:00:00")]
            return httpx.Response(200,json=dict(items=[show(identifier,clock) for identifier,clock in shows
                if clock>=request.url.params['start_after']],has_more=False,next_offset=None))
        assert path == '/internal/v1/sales/11'
        observations.append('read prices')
        return httpx.Response(200,json=show(11,'20:15:00'))

    from ai_service.schemas import AssistantPlan, PlannerContext

    steps = iter([
        llm.FunctionCall("get_showtimes", {}, [], "call_0"),
        llm.FunctionCall("get_seat_availability", {"showtime_id": 11}, [], "call_1"),
        llm.FunctionCall("get_ticket_prices", {"showtime_id": 11}, [], "call_2"),
    ])
    monkeypatch.setattr(llm, "plan", lambda *args, **kwargs: AssistantPlan(
        intent="react_lookup", context=PlannerContext(party_size=2, show_date=tomorrow, start_after=start_after)))
    monkeypatch.setattr(react_lookup, "function_step", lambda *args: next(steps))
    with client_factory(owner, llm_provider="openai", direct_reads_enabled=True) as client:
        response = client.post("/ai/chat", headers=HEADERS, json={
            "message": f"Tìm các suất phim X tại rạp Y tối mai {window}. "
                       "Nếu suất đầu còn đủ hai ghế thì báo giá. Nếu không đủ thì kiểm tra suất tiếp theo.",
        })
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["mode"] == "react_lookup" and data["status"] == "ok"
    assert "90,000 VND" in data["answer"]
    assert [source["id"] for source in data["sources"]] == ["showtime:11", "showtime:12", "price:1"]
    assert observations == ["read showtimes", "checked seats", "read prices"]


def test_planner_can_trigger_react_lookup_without_preset_phrase(client_factory, monkeypatch):
    from ai_service.schemas import AssistantPlan, PlannerContext

    day = (date.today() + timedelta(days=3)).isoformat()
    message = f"Kiểm tra giúp mình suất sớm nhất phim X ở rạp Y ngày {day} có đủ 2 chỗ không và báo giá, hết thì xem suất kế nhé."
    assert not applies(folded(message))

    def owner(request):
        path = request.url.path
        if path.endswith("/matches"):
            return httpx.Response(200, json={"film_id": [{"id": 1, "name": "Phim X"}], "theater_id": [{"id": 2, "name": "Rạp Y"}]})
        if path.endswith("/context"):
            return httpx.Response(200, json={"film_name": "Phim X", "theater_name": "Rạp Y"})
        if path.endswith("/available-count"):
            return httpx.Response(200, json={"showtime_id": 11, "available_seats": 3})
        call = json.loads(request.content)["call"]
        if call["name"] == "get_showtimes":
            return httpx.Response(200, json=[
                {"id": "showtime:11", "title": "Suất 20:00", "text": "01/12/2030, 20:00, định dạng 2D, mã suất 11.",
                 "url": "/seat-selection/11", "kind": "live"},
                {"id": "showtime:12", "title": "Suất 21:30", "text": "01/12/2030, 21:30, định dạng 2D, mã suất 12.",
                 "url": "/seat-selection/12", "kind": "live"},
            ])
        assert call["name"] == "get_ticket_prices"
        return httpx.Response(200, json=[
            {"id": "price:1", "title": "Ghế thường", "text": "Suất 11, ghế thường: 90,000 VND.", "url": "/seat-selection/11", "kind": "live"}
        ])

    monkeypatch.setattr(llm, "plan", lambda *args, **kwargs: AssistantPlan(
        intent="react_lookup", context=PlannerContext(party_size=2)))
    steps = iter([
        llm.FunctionCall("get_showtimes", {}, [], "call_0"),
        llm.FunctionCall("get_seat_availability", {"showtime_id": 11}, [], "call_1"),
        llm.FunctionCall("get_ticket_prices", {"showtime_id": 11}, [], "call_2"),
    ])
    monkeypatch.setattr(react_lookup, "function_step", lambda *args: next(steps))
    with client_factory(owner, llm_provider="openai", openai_api_key="fixture-token", react_lookup_enabled=True) as client:
        response = client.post("/ai/chat", headers=HEADERS, json={"message": message})
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["mode"] == "react_lookup" and data["status"] == "ok"
    assert data["tool"] == "react_lookup"
    assert "Suất đầu (20:00) còn 3 ghế trống" in data["answer"]
    assert "Ghế thường: 90,000 VND." in data["answer"]
