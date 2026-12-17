from datetime import timedelta

import pytest
from sqlalchemy import create_engine
from sqlmodel import Session

from ai_service import chat, llm
from ai_service.config import Settings
from ai_service.models import Base, utcnow
from ai_service.rag import retrieve, upsert_document
from ai_service.schemas import AssistantPlan, ChatRequest, ToolContext
from ai_support import FakeCache
from test_chat_context import Reader


def test_single_keyword_retrieval_still_respects_approval_scope_and_missing_terms():
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        data = dict(source_id='book', title='Cinematography', version='1',
                    source_url='/book', effective_at=utcnow()-timedelta(days=1),
                    provenance={'scope': 'film_education'},
                    content='Cinematography is the art of motion picture photography.')
        upsert_document(db, data | {'approved': True})
        assert len(retrieve(db, 'Cinematography là gì?', scope='film_education')) == 1
        assert retrieve(db, 'Cinematography là gì?', scope='policy') == []
        assert retrieve(db, 'Unrelatedxyz là gì?', scope='film_education') == []
        assert retrieve(db, 'là gì?', scope='film_education') == []
        upsert_document(db, data | {'approved': False})
        assert retrieve(db, 'Cinematography là gì?', scope='film_education') == []
    engine.dispose()


@pytest.mark.parametrize('pending,context,reply,expected', [
    ('Lịch chiếu?', {'theater_id': 1, 'show_date': Reader.day}, 'Phim thử nghiệm', 'get_showtimes'),
    ('Lịch chiếu?', {'film_id': 1, 'show_date': Reader.day}, 'Rạp cũ', 'get_showtimes'),
    ('Giá vé?', {}, 'Mã suất 1', 'get_ticket_prices'),
    ('Lịch chiếu?', {}, 'Nội dung Phim thử nghiệm', 'search_films'),
    ('Lịch chiếu?', {}, 'Cách đặt vé?', None),
])
def test_pending_lookup_with_planner(pending, context, reply, expected, monkeypatch):
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    settings = Settings(database_url='sqlite://', redis_url='redis://localhost/0',
                        llm_provider='openai', openai_api_key='test-key')
    cache, reader = FakeCache(), Reader()
    monkeypatch.setattr(llm, 'plan', lambda _settings, message, *_args: AssistantPlan(intent=chat.detect_intent(message)))
    monkeypatch.setattr(llm, 'tool_loop_step', lambda *_args, **_kw: (_ for _ in ()).throw(llm.ToolsUnsupported('offline')))
    with Session(engine) as db:
        first = chat.chat(db, 1, ChatRequest(message=pending, context=ToolContext(**context)), cache, reader, settings)
        monkeypatch.setattr(llm, 'plan', lambda *args: AssistantPlan(
            intent='knowledge' if reply == 'Cách đặt vé?' else 'search_films'))
        second = chat.chat(db, 1, ChatRequest(message=reply, conversation_id=first['conversation_id']), cache, reader, settings)
        assert second['tool'] == expected
    engine.dispose()


@pytest.mark.parametrize('message,expected', [
    ('Giá vé mã suất 1?', 'get_ticket_prices'),
    ('Mã suất 1 còn ghế nào?', 'get_seat_availability'),
])
def test_explicit_lookup_calls_planner_when_llm_enabled(message, expected, monkeypatch):
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    settings = Settings(database_url='sqlite://', redis_url='redis://localhost/0',
                        llm_provider='openai', openai_api_key='test-key')
    calls = []
    def planner(*args):
        calls.append(args)
        return AssistantPlan(intent=expected)
    monkeypatch.setattr(llm, 'plan', planner)
    monkeypatch.setattr(llm, 'tool_loop_step', lambda *_args, **_kw: (_ for _ in ()).throw(llm.ToolsUnsupported('offline')))
    with Session(engine) as db:
        result = chat.chat(db, 1, ChatRequest(message=message), FakeCache(), Reader(), settings)
    assert result['tool'] == expected and result['status'] == 'ok'
    assert len(calls) == 1
    engine.dispose()


@pytest.mark.parametrize('message,expected', [
    ('Có phim gì hay không?', 'get_showing_films'),
    ('Danh sách phim', 'get_showing_films'),
    ('Tôi muốn xem lịch chiếu phim Dune', 'get_showtimes'),
    ('Tôi muốn xem giá vé mã suất 1', 'get_ticket_prices'),
    ('Tôi muốn xem ghế trống mã suất 1', 'get_seat_availability'),
    ('Ngày mai muốn xem phim hài', 'recommend'),
    ('Mấy giờ rạp mở cửa?', 'knowledge'),
    ('Rạp đóng cửa mấy giờ?', 'knowledge'),
    ('Phim này chiếu mấy giờ?', 'get_showtimes'),
])
def test_detect_intent_regressions(message, expected):
    assert chat.detect_intent(message) == expected


@pytest.mark.parametrize("question", [
    "Tôi nên chọn góc máy nào cho cảnh này?",  # Development Q23
    "Ghế đó của tôi chưa?",  # Development Q24
])
def test_ambiguous_chat_questions_use_normal_retrieval(question, monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    settings = Settings(database_url="sqlite://", redis_url="redis://localhost/0", llm_provider="disabled")
    retrieved_questions = []

    def retrieve_empty(db, query, scope, **options):
        retrieved_questions.append(query)
        return [], "disabled", []

    monkeypatch.setattr(chat, "retrieve_knowledge", retrieve_empty)
    with Session(engine) as db:
        result = chat.chat(db, 1, ChatRequest(message=question), FakeCache(), Reader(), settings)
    engine.dispose()

    assert retrieved_questions == [question]
    assert result["status"] == "no_evidence"
    assert result["sources"] == []
    assert result["tool"] is None
    assert "booking" not in result


def test_knowledge_retrieval_fallback_failure_returns_tool_unavailable(monkeypatch):
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    settings = Settings(database_url='sqlite://', redis_url='redis://localhost/0', writes_enabled=True)
    cache = FakeCache()

    def broken(*args, **kwargs):
        raise RuntimeError('Retrieval down')

    monkeypatch.setattr(chat, 'retrieve_knowledge', broken)
    with Session(engine) as db:
        result = chat.chat(db, 1, ChatRequest(message='Mấy giờ rạp mở cửa?'), cache, Reader(), settings)
    assert result['status'] == 'tool_unavailable'
    assert result['mode'] == 'retrieval_unavailable'
    assert result['sources'] == []
    assert cache.values == {}
    engine.dispose()


def test_knowledge_retrieval_fallback_receives_deadline_and_recovers(monkeypatch):
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    settings = Settings(database_url='sqlite://', redis_url='redis://localhost/0', writes_enabled=True)
    calls = []

    def flaky(*args, **kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            raise RuntimeError('Primary strategy unavailable')
        return ([{'id': 'doc:1', 'title': 'Giờ mở cửa', 'text': 'Rạp mở cửa từ 8h sáng.', 'url': '/faq', 'kind': 'document'}], 'disabled', [])

    monkeypatch.setattr(chat, 'retrieve_knowledge', flaky)
    with Session(engine) as db:
        result = chat.chat(db, 1, ChatRequest(message='Mấy giờ rạp mở cửa?'), FakeCache(), Reader(), settings)
    assert len(calls) == 2
    assert calls[1].get('deadline') is not None
    assert result['status'] == 'ok'
    assert result['mode'] == 'retrieval_unavailable'
    assert '8h' in result['answer']
    engine.dispose()


def test_reader_deadline_is_capped_by_chat_budget_on_standard_turns():
    from time import monotonic

    class DeadlinedReader(Reader):
        def __init__(self):
            self.deadline = monotonic() + 100

    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    settings = Settings(database_url='sqlite://', redis_url='redis://localhost/0', writes_enabled=True)
    reader = DeadlinedReader()
    cache = FakeCache()
    with Session(engine) as db:
        result = chat.chat(db, 1, ChatRequest(message='Lịch chiếu?'), cache, reader, settings)
    assert result['status'] == 'needs_clarification'
    assert reader.deadline <= monotonic() + chat.CHAT_INFERENCE_BUDGET
    assert cache.values == {}
    engine.dispose()


def test_openai_llm_first_can_route_natural_showing_films_query(monkeypatch):
    class ListingReader(Reader):
        def showing_films(self, context):
            return ([{'id': 'film:7', 'title': 'Phim hay', 'text': 'Phim hay', 'url': '/movie/7', 'kind': 'film'}], False)

    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    settings = Settings(database_url='sqlite://', redis_url='redis://localhost/0',
                        writes_enabled=True, llm_provider='openai', openai_api_key='test-key')
    monkeypatch.setattr(llm, 'plan', lambda *args: AssistantPlan(intent='get_showing_films'))
    with Session(engine) as db:
        result = chat.chat(db, 1, ChatRequest(message='Dạo này ở rạp có gì xem không?', context=ToolContext(film_id=1)),
                           FakeCache(), ListingReader(), settings)
    assert result['tool'] == 'get_showing_films'
    assert result['mode'] == 'model_planned'
    assert result['status'] == 'ok'
    assert result['context']['film_id'] is None
    assert 'Phim hay' in result['answer']
    engine.dispose()


def test_openai_calls_planner_for_policy_and_out_of_scope(monkeypatch):
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    settings = Settings(database_url='sqlite://', redis_url='redis://localhost/0',
                        writes_enabled=True, llm_provider='openai', openai_api_key='test-key')
    calls = []
    intents = iter(['knowledge', 'out_of_scope'])
    monkeypatch.setattr(llm, 'plan', lambda *args: calls.append(args) or AssistantPlan(intent=next(intents)))
    with Session(engine) as db:
        policy = chat.chat(db, 1, ChatRequest(message='Chính sách hoàn tiền thế nào?'), FakeCache(), Reader(), settings)
        oos = chat.chat(db, 1, ChatRequest(message='Đặt hộ tôi 2 vé tối nay'), FakeCache(), Reader(), settings)
    assert policy['tool'] is None
    assert oos['status'] == 'out_of_scope'
    assert len(calls) == 2
    engine.dispose()


def test_planner_midnight_does_not_override_evening_start_after(monkeypatch):
    from datetime import time
    from ai_service.schemas import PlannerContext

    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    settings = Settings(database_url='sqlite://', redis_url='redis://localhost/0', llm_provider='openai',
                        openai_api_key='sk-test')
    monkeypatch.setattr(
        llm,
        'plan',
        lambda *args: AssistantPlan(
            intent='recommend',
            context=PlannerContext(genre='Hài', party_size=2, budget_amount=200000, budget_scope='total',
                                   start_after=time(0, 0)),
        ),
    )
    with Session(engine) as db:
        result = chat.chat(
            db,
            1,
            ChatRequest(message='Tối mai tôi muốn xem phim hài, hai người, tổng dưới 200k'),
            FakeCache(),
            Reader(),
            settings,
        )
    assert result['context']['start_after'] == '18:00:00'
    engine.dispose()


@pytest.mark.parametrize('message', ['Mã suất 1 giá vé bao nhiêu?', 'Giá vé mã suất 1, suất đầu tiên?'])
def test_explicit_showtime_clears_stale_carried_context(message):
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    settings = Settings(database_url='sqlite://', redis_url='redis://localhost/0', llm_provider='disabled')
    cache, reader = FakeCache(), Reader()
    with Session(engine) as db:
        first = chat.chat(
            db,
            1,
            ChatRequest(message='Nội dung Phim không có suất'),
            cache,
            reader,
            settings,
        )
        assert first['context']['film_id'] == 2
        second = chat.chat(
            db,
            1,
            ChatRequest(
                message=message,
                conversation_id=first['conversation_id'],
                context=ToolContext(**first['context']),
            ),
            cache,
            reader,
            settings,
        )
    assert second['status'] == 'ok'
    assert second['tool'] == 'get_ticket_prices'
    assert second['context']['showtime_id'] == 1
    assert second['context']['film_id'] is None
    engine.dispose()


@pytest.mark.parametrize('followup', ['Suất đầu tiên giá vé bao nhiêu?', 'Suất thứ nhất giá vé bao nhiêu?'])
def test_first_ordinal_followup_selects_first_showtime(followup):
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    settings = Settings(database_url='sqlite://', redis_url='redis://localhost/0', llm_provider='disabled')
    cache, reader = FakeCache(), Reader()
    original_run = reader.run

    def run_with_showtimes(call, evening=False):
        if call.name == 'get_showtimes':
            return [dict(id='showtime:1', title='Suất 1', text='Suất 1', url='/seat-selection/1', kind='live')]
        return original_run(call, evening)

    reader.run = run_with_showtimes
    with Session(engine) as db:
        first = chat.chat(
            db,
            1,
            ChatRequest(message='Lịch chiếu?', context=ToolContext(film_id=1, theater_id=1, show_date=Reader.day)),
            cache,
            reader,
            settings,
        )
        second = chat.chat(
            db,
            1,
            ChatRequest(message=followup, conversation_id=first['conversation_id']),
            cache,
            reader,
            settings,
        )
    assert second['status'] == 'ok'
    assert second['tool'] == 'get_ticket_prices'
    assert second['context']['showtime_id'] == 1
    engine.dispose()


def test_out_of_scope_actions_take_precedence_over_personal_order():
    assert chat.detect_intent('Thanh toán hộ đơn hàng của tôi') == 'out_of_scope'
    assert chat.detect_intent('Đặt hộ tôi vé của tôi') == 'out_of_scope'
    assert chat.detect_intent('Kiểm tra đơn hàng của tôi') == 'get_my_booking'


def test_infer_preferences_supports_spaced_hour_and_extra_genres():
    from datetime import time

    ctx = chat.infer_preferences('Tôi muốn xem phim viễn tưởng sau 19 giờ', ToolContext())
    assert ctx.genre == 'Viễn tưởng'
    assert ctx.start_after == time(19, 0)


@pytest.mark.parametrize('message', [
    'Phim nào hợp cho hai người, tổng dưới 200k?',
    'Phim hài nào hợp cho hai người, tổng dưới 200k?',
    'Phim nào hợp cho hai người, tổng 200.000đ?',
])
def test_film_discovery_keeps_group_budget_through_date_followup(monkeypatch, message):
    from types import SimpleNamespace

    class RecommendationReader(Reader):
        settings = SimpleNamespace(booking_origin='http://booking')
        options = None

        def call(self, origin, method, path, *, json):
            assert path == '/internal/v1/booking-read/options'
            self.options = json
            return {'items': []}

        def showing_films(self, context):
            pytest.fail('A catalogue list ignores group size and budget')

    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    settings = Settings(database_url='sqlite://', redis_url='redis://localhost/0',
                        llm_provider='openai', openai_api_key='test-key')
    reader, cache = RecommendationReader(), FakeCache()
    monkeypatch.setattr(llm, 'plan', lambda *args, **kwargs: AssistantPlan(intent='recommend'))
    with Session(engine) as db:
        first = chat.chat(db, 1, ChatRequest(message=message),
                          cache, reader, settings)
        assert first['status'] == 'needs_clarification' and first['missing_fields'] == ['show_date']
        assert first['context']['party_size'] == 2
        assert first['context']['budget_amount'] == '200000'
        assert reader.options is None

        chat.chat(db, 1, ChatRequest(message=Reader.day.isoformat(), conversation_id=first['conversation_id']),
                  cache, reader, settings)
    assert reader.options['party_size'] == 2
    assert reader.options['budget_total'] == '200000'
    assert reader.options['show_date'] == Reader.day.isoformat()
    engine.dispose()


@pytest.mark.parametrize('message,planned_date,selected_date,expected', [
    ('Rạp có gì xem thứ Sáu này?', '2030-12-06', '2030-12-07', '2030-12-06'),
    ('Phim nào có suất chiếu thứ Sáu này?', '2030-12-06', '2030-12-07', '2030-12-06'),
    ('Rạp có gì xem 2030-12-08?', '2030-12-06', '2030-12-07', '2030-12-08'),
    ('Dạo này rạp có gì xem?', None, '2030-12-07', '2030-12-07'),
    ('Dạo này rạp có gì xem?', None, None, None),
    ('Dạo này rạp có gì xem?', Reader.day.isoformat(), None, None),
])
def test_model_listing_only_uses_dates_from_the_current_turn(message, planned_date, selected_date, expected, monkeypatch):
    from ai_service.schemas import PlannerContext

    class ListingReader(Reader):
        listing_context = None

        def showing_films(self, context):
            self.listing_context = context
            return [], False

    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    settings = Settings(database_url='sqlite://', redis_url='redis://localhost/0',
                        llm_provider='openai', openai_api_key='test-key')
    reader, cache = ListingReader(), FakeCache()
    plans = iter([
        AssistantPlan(intent='get_ticket_prices'),
        AssistantPlan(intent='get_showing_films', context=PlannerContext(show_date=planned_date)),
    ])
    monkeypatch.setattr(llm, 'plan', lambda *args, **kwargs: next(plans))
    with Session(engine) as db:
        first = chat.chat(db, 1, ChatRequest(message='Giá vé mã suất 1?',
                          context=ToolContext(film_id=1, show_date=Reader.day)), cache, reader, settings)
        assert first['context']['showtime_id'] == 1
        assert first['context']['show_date'] == Reader.day.isoformat()
        turn_context = ToolContext(**(first['context'] | {'show_date': selected_date or Reader.day}))
        result = chat.chat(db, 1, ChatRequest(message=message, context=turn_context,
                           conversation_id=first['conversation_id']), cache, reader, settings)
    assert result['tool'] == 'get_showing_films'
    assert reader.listing_context.model_dump(mode='json')['show_date'] == expected
    assert reader.listing_context.film_id is reader.listing_context.showtime_id is None
    engine.dispose()


def test_total_ticket_count_is_not_a_budget():
    context = chat.infer_preferences('Phim nào hợp cho tổng 2 người?', ToolContext())
    assert context.party_size == 2
    assert context.budget_amount is None


@pytest.mark.parametrize('message,expected', [
    ('Có phim hành động nào hay không?', 'get_showing_films'),
    ('Có phim hành động không?', 'get_showing_films'),
    ('Có phim hành động nào sắp chiếu không?', 'get_upcoming_films'),
])
def test_genre_discovery_routes_to_film_listing(message, expected):
    assert chat.detect_intent(message) == expected


def test_showing_films_includes_genre_and_supports_genre_followup():
    from ai_service.read_client import film_list_evidence

    films = [
        {'id': 7, 'title': 'Mật Vụ', 'genre': 'Hành động'},
        {'id': 8, 'title': 'Nhà Bà Nữ', 'genre': 'Tình cảm'},
    ]
    all_evidence, _ = film_list_evidence(films)
    assert all_evidence[0]['text'] == 'Mật Vụ — Thể loại: Hành động'

    class GenreListingReader(Reader):
        def showing_films(self, context):
            filtered = [f for f in films if not context.genre or context.genre in f['genre']]
            return film_list_evidence(filtered)

    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    settings = Settings(database_url='sqlite://', redis_url='redis://localhost/0', llm_provider='disabled')
    cache, reader = FakeCache(), GenreListingReader()
    with Session(engine) as db:
        first = chat.chat(db, 1, ChatRequest(message='Những phim đang chiếu'), cache, reader, settings)
        assert 'Mật Vụ — Thể loại: Hành động' in first['answer']
        assert 'Nhà Bà Nữ — Thể loại: Tình cảm' in first['answer']
        followup = chat.chat(db, 1, ChatRequest(message='Có phim hành động nào hay không?',
                             conversation_id=first['conversation_id']), cache, reader, settings)
    assert followup['tool'] == 'get_showing_films'
    assert followup['context']['genre'] == 'Hành động'
    assert 'Mật Vụ — Thể loại: Hành động' in followup['answer']
    assert 'Nhà Bà Nữ' not in followup['answer']
    engine.dispose()


def test_listing_and_booking_tools_are_registered_in_tool_call():
    from ai_service.schemas import ToolCall
    from ai_service.tools import missing_fields, run_tool

    class ToolReader(Reader):
        def showing_films(self, context):
            return ([{'id': 'film:1', 'title': 'A', 'text': 'A — Thể loại: Hài', 'url': '/movie/1', 'kind': 'film'}], False)

        def upcoming_films(self, context):
            return ([{'id': 'film:2', 'title': 'B', 'text': 'B — Thể loại: Hành động', 'url': '/movie/2', 'kind': 'film'}], False)

    class FakeBooking:
        def get_my_booking(self, message):
            return 'Vé đã được phát hành.', 'ok', {'booking_id': 99}

    reader = ToolReader()
    for name in ('get_showing_films', 'get_upcoming_films', 'get_my_booking'):
        call = ToolCall(name=name)
        assert missing_fields(call) == []
    assert run_tool(reader, ToolCall(name='get_showing_films'))[0]['id'] == 'film:1'
    assert run_tool(reader, ToolCall(name='get_upcoming_films'))[0]['id'] == 'film:2'
    assert run_tool(reader, ToolCall(name='get_my_booking'), booking=FakeBooking(), message='đơn #99')[1] == 'ok'


def test_partial_and_fuzzy_entity_matching_in_chat(monkeypatch):
    from ai_service.read_client import Matches
    from ai_service.schemas import PlannerContext

    class FuzzyReader(Reader):
        def matches(self, message, *, film_name='', theater_name=''):
            films = []
            if film_name == 'Dune':
                films = [dict(id=1, name='Dune: Phần Hai', fuzzy=False)]
            elif film_name == 'Dunn':
                films = [dict(id=1, name='Dune: Phần Hai', fuzzy=True)]
            theaters = []
            if theater_name == 'CGV':
                theaters = [dict(id=1, name='CGV Vincom', fuzzy=False), dict(id=2, name='CGV Aeon', fuzzy=False)]
            return Matches(film_id=films, theater_id=theaters)

        def run(self, call, evening=False):
            if call.name == 'search_films':
                assert call.context.film_id == 1 or call.query == 'Dune'
                return [dict(id='film:1', title='Dune: Phần Hai', text='Dune: Phần Hai.', url='/movie/1', kind='film')]
            return super().run(call, evening)

    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    settings = Settings(database_url='sqlite://', redis_url='redis://localhost/0',
                        llm_provider='openai', openai_api_key='test-key')
    cache, reader = FakeCache(), FuzzyReader()
    with Session(engine) as db:
        monkeypatch.setattr(llm, 'plan', lambda *args: AssistantPlan(
            intent='get_showtimes', context=PlannerContext(film_name='Dune', theater_name='CGV', show_date=Reader.day)))
        ambiguous = chat.chat(db, 1, ChatRequest(message='Lịch chiếu Dune ở CGV'), cache, reader, settings)
        assert ambiguous['status'] == 'needs_clarification'
        assert ambiguous['context']['film_id'] == 1
        assert 'CGV Vincom' in ambiguous['answer'] and 'CGV Aeon' in ambiguous['answer']

        monkeypatch.setattr(llm, 'plan', lambda *args: AssistantPlan(
            intent='get_showtimes', context=PlannerContext(film_name='Dunn', show_date=Reader.day)))
        fuzzy = chat.chat(db, 1, ChatRequest(message='Lịch chiếu Dunn'), cache, reader, settings)
        assert fuzzy['status'] == 'needs_clarification'
        assert fuzzy['context']['film_id'] is None
        assert 'Ý bạn là phim Dune: Phần Hai phải không?' == fuzzy['answer']

        monkeypatch.setattr(llm, 'plan', lambda *args: AssistantPlan(
            intent='search_films', context=PlannerContext(film_name='Dune')))
        search = chat.chat(db, 1, ChatRequest(message='Thông tin phim Dune'), cache, reader, settings)
        assert search['status'] == 'ok'
        assert 'Dune: Phần Hai' in search['answer']
    engine.dispose()


class BrandReader(Reader):
    theaters = {1: 'CGV Vincom Landmark 81', 2: 'CGV Crescent Mall', 3: 'BHD Star Bitexco'}

    def __init__(self):
        self.listing_context = None

    def matches(self, message, *, film_name='', theater_name=''):
        from types import SimpleNamespace
        from ai_service.rag import folded

        wanted = folded(theater_name or message)
        rows = [SimpleNamespace(id=i, name=n, fuzzy=False) for i, n in self.theaters.items()
                if wanted and wanted in folded(n)]
        return SimpleNamespace(film_id=[], theater_id=rows)

    def showing_films(self, context):
        self.listing_context = context
        return ([{'id': 'film:1', 'title': 'Phim thử nghiệm', 'text': 'Phim thử nghiệm', 'url': '/movie/1', 'kind': 'film'}], False)


def _listing_chat(message):
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    reader = BrandReader()
    settings = Settings(database_url='sqlite://', redis_url='redis://localhost/0', llm_provider='disabled')
    with Session(engine) as db:
        result = chat.chat(db, 1, ChatRequest(message=message), FakeCache(), reader, settings)
    engine.dispose()
    return result, reader


def test_listing_by_theater_brand_asks_which_theater():
    # Regression: "rạp CGV" matched nothing and the answer listed films from every theater.
    result, reader = _listing_chat('Ngày mai rạp CGV chiếu phim gì?')
    assert result['status'] == 'needs_clarification'
    assert result['missing_fields'] == ['theater_id']
    assert 'CGV Vincom Landmark 81' in result['answer'] and 'CGV Crescent Mall' in result['answer']
    assert 'BHD' not in result['answer']
    assert reader.listing_context is None


def test_listing_by_specific_theater_filters_that_theater():
    result, reader = _listing_chat('Ngày mai rạp CGV Crescent Mall chiếu phim gì?')
    assert result['status'] == 'ok'
    assert reader.listing_context.theater_id == 2
    assert 'tại CGV Crescent Mall' in result['answer']
