from copy import deepcopy
from datetime import datetime, timedelta
from types import SimpleNamespace
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import create_engine, select
from sqlmodel import Session

from ai_service import chat, llm
from ai_service.config import Settings
from ai_service.models import AIConversation, AIMessage, Base
from ai_service.read_client import Matches
from ai_service.schemas import AssistantPlan, ChatRequest, ToolContext
from ai_support import FakeCache


DAY = (datetime.now(ZoneInfo('Asia/Ho_Chi_Minh')).date() + timedelta(days=1))
SHOWS = [
    dict(id='showtime:80', title='Suất 10:00',
         text=f'{DAY:%d/%m/%Y}, 10:00, định dạng IMAX, mã suất 80.', url='/seat-selection/80', kind='live'),
    dict(id='showtime:83', title='Suất 14:00',
         text=f'{DAY:%d/%m/%Y}, 14:00, định dạng 2D, mã suất 83.', url='/seat-selection/83', kind='live'),
]


class CinemaReader:
    def names(self, context):
        return SimpleNamespace(film_name='Dune: Phần 2' if context.film_id else None,
                               theater_name='CGV Landmark 81' if context.theater_id else None)

    def matches(self, message, **kwargs):
        return Matches(film_id=[dict(id=1, name='Dune: Phần 2')] if 'Dune' in message else [],
                       theater_id=[dict(id=2, name='CGV Landmark 81')] if 'Landmark' in message else [])

    def run(self, call, evening=False):
        if call.name == 'get_showtimes':
            return deepcopy(SHOWS)
        if call.name == 'search_films':
            return [dict(id='film:1', title='Dune: Phần 2', text='Dune: Phần 2. Thể loại: Phiêu lưu.',
                         url='/movie/1', kind='film')]
        if call.name == 'get_ticket_prices':
            return [dict(id='price:1', title='Standard', text=f'Suất {call.context.showtime_id}, ghế Standard: 75,000 VND.',
                         url=f'/seat-selection/{call.context.showtime_id}', kind='live')]
        return [dict(id='seats:80', title='Ghế trống', text='Suất 80: 8/100 ghế đang trống. Cần kiểm tra lại khi chọn ghế.',
                     url='/seat-selection/80', kind='live')]


@pytest.fixture
def session():
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        yield db
    engine.dispose()


def settings(provider='disabled'):
    return Settings(database_url='sqlite://', redis_url='redis://localhost/0', llm_provider=provider,
                    openai_api_key='test-key', react_lookup_enabled=False)


def turn(db, message, *, previous=None, context=None, provider='disabled'):
    return chat.chat(db, 1, ChatRequest(message=message, conversation_id=previous,
                     context=ToolContext(**(context or {}))), FakeCache(), CinemaReader(), settings(provider))


def test_clarification_keeps_known_film_and_venue_and_asks_one_field(session):
    first = turn(session, 'Lịch chiếu Dune')
    assert first['missing_fields'] == ['theater_id', 'show_date']
    assert first['answer'].count('?') == 1
    assert 'Dune' in first['answer'] and 'rạp' in first['answer']
    assert 'ngày' not in first['answer']
    second = turn(session, 'CGV Landmark 81', previous=first['conversation_id'])
    assert second['missing_fields'] == ['show_date']
    assert 'Dune' in second['answer'] and 'CGV Landmark 81' in second['answer']
    assert 'ngày nào' in second['answer']
    third = turn(session, 'ngày mai', previous=first['conversation_id'])
    assert third['status'] == 'ok' and third['context']['show_date'] == DAY.isoformat()
    assert '10:00' in third['answer'] and '14:00' in third['answer']
    assert 'mã suất' not in third['answer'] and 'Dune' in third['answer']
    assert third['links'][0]['url'] == '/seat-selection/80'


@pytest.mark.parametrize('message,selected', [('Suất đầu giá vé bao nhiêu?', 80), ('Giá vé suất 14 giờ', 83)])
def test_readable_showtimes_keep_selection_by_order_and_clock(session, message, selected):
    first = turn(session, 'Lịch chiếu Dune tại CGV Landmark 81 ngày mai')
    second = turn(session, message, previous=first['conversation_id'])
    assert second['status'] == 'ok' and second['context']['showtime_id'] == selected
    assert '75,000' in second['answer'] and f'Suất {selected}' not in second['answer']
    assert second['links'][0]['url'] == f'/seat-selection/{selected}'


def draft(text='Bạn có thể xem suất 10:00 IMAX.', source_id='showtime:80'):
    return dict(sentences=[dict(source_id=source_id, text=text)])


def compose(monkeypatch, output, *, sources=None, deadline=100, now=90, provider='openai', intent='get_showtimes'):
    from ai_service import replies

    def generate(_settings, schema, instructions, payload, **kwargs):
        assert kwargs['deadline'] <= deadline
        assert 'url' not in str(payload['evidence']).lower()
        if isinstance(output, Exception):
            raise output
        return schema.model_validate(output)

    monkeypatch.setattr(replies, 'structured', generate)
    monkeypatch.setattr(replies, 'monotonic', lambda: now)
    return replies.compose_reply(settings(provider), question='Có suất nào?', intent=intent,
        context=ToolContext(film_id=1, theater_id=2, show_date=DAY, film_name='Dune', theater_name='CGV Landmark 81'),
        sources=deepcopy(sources if sources is not None else SHOWS[:1]), cards=[],
        fallback='Lịch chiếu dự phòng', deadline=deadline)


def test_composer_uses_supported_text_and_backend_followup(monkeypatch):
    text = compose(monkeypatch, draft())
    assert 'Bạn có thể xem suất 10:00 IMAX.' in text
    assert text.count('?') <= 1 and 'mã suất' not in text


@pytest.mark.parametrize('bad', [
    draft(source_id='showtime:999'), draft('Suất 10:30 IMAX.'), draft('Suất 14:00 IMAX.'),
    draft('Suất 10:00 3D.'), draft('Suất 10:00 có giá 80,000 VND.'),
    draft('Suất 10:00 còn 10 ghế.'), draft('Xem tại https://evil.test.'),
    draft('Chọn /seat-selection/999.'), draft('Mã suất 80.'), draft('Suất 80.'),
    draft('Mình đã giữ ghế cho bạn.'), draft('IMAX rẻ hơn 2D.'), draft('Có ghế liền nhau.'),
    draft('Phim này hay nhất.'), draft('Bạn đi ngày nào?'),
    dict(sentences=[]), ValueError('bad JSON'), TimeoutError('slow model'),
])
def test_composer_rejects_unverified_or_invalid_content(monkeypatch, bad):
    assert compose(monkeypatch, bad) == 'Lịch chiếu dự phòng'


@pytest.mark.parametrize('provider,now', [('disabled', 90), ('openai', 99.1), ('openai', 100)])
def test_composer_skips_disabled_or_exhausted_budget(monkeypatch, provider, now):
    from ai_service import replies
    monkeypatch.setattr(replies, 'structured', lambda *a, **k: pytest.fail('Must not call the model'))
    monkeypatch.setattr(replies, 'monotonic', lambda: now)
    assert replies.compose_reply(settings(provider), question='Lịch chiếu?', intent='get_showtimes',
        context=ToolContext(), sources=SHOWS, cards=[], fallback='Dự phòng', deadline=100) == 'Dự phòng'


def test_composer_cannot_reorder_or_drop_showtime_options(monkeypatch):
    output = dict(sentences=[dict(source_id='showtime:83', text='Suất 14:00 2D.'),
                             dict(source_id='showtime:80', text='Suất 10:00 IMAX.')])
    assert compose(monkeypatch, output, sources=SHOWS) == 'Lịch chiếu dự phòng'
    assert compose(monkeypatch, draft(), sources=SHOWS) == 'Lịch chiếu dự phòng'


@pytest.mark.parametrize('text', ['Còn 81 ghế trống.', 'Còn 100 ghế trống.', 'Giá vé 8 VND.', 'Suất 10:00:00 IMAX.'])
def test_composer_does_not_reuse_venue_capacity_or_clock_digits_as_other_facts(monkeypatch, text):
    seats = [dict(id='seats:80', title='Ghế trống', text='Suất 80: 8/100 ghế đang trống.',
                  url='/seat-selection/80', kind='live')]
    assert compose(monkeypatch, draft(text, 'seats:80'), sources=seats,
                   intent='get_seat_availability') == 'Lịch chiếu dự phòng'


def test_composer_can_describe_available_seats_without_repeating_capacity(monkeypatch):
    seats = [dict(id='seats:80', title='Ghế trống', text='Suất 80: 8/100 ghế đang trống.',
                  url='/seat-selection/80', kind='live')]
    result = compose(monkeypatch, draft('Còn 8 ghế trống lúc tra cứu.', 'seats:80'), sources=seats,
                     intent='get_seat_availability')
    assert 'Còn 8 ghế trống lúc tra cứu.' in result


def test_clock_selection_refreshes_options_saved_before_clock_metadata(session):
    first = turn(session, 'Lịch chiếu Dune tại CGV Landmark 81 ngày mai')
    conversation = session.get(AIConversation, UUID(first['conversation_id']))
    state = deepcopy(conversation.context)
    for option in state['options']:
        option.pop('start_time', None)
    conversation.context = state
    session.commit()
    result = turn(session, 'Giá vé suất 14 giờ', previous=first['conversation_id'])
    assert result['status'] == 'ok' and result['context']['showtime_id'] == 83


def test_successful_composition_is_saved_without_changing_actions(session, monkeypatch):
    from ai_service import replies
    monkeypatch.setattr(llm, 'plan', lambda *a: AssistantPlan(intent='get_showtimes'))
    calls = []

    def generate(_settings, schema, instructions, payload, **kwargs):
        calls.append(payload)
        return schema.model_validate(dict(sentences=[
            dict(source_id='showtime:80', text='Bạn có thể xem suất 10:00 IMAX.'),
            dict(source_id='showtime:83', text='Hoặc chọn suất 14:00 2D.')]))

    monkeypatch.setattr(replies, 'structured', generate)
    result = turn(session, 'Lịch chiếu Dune tại CGV Landmark 81 ngày mai', provider='openai')
    assert len(calls) == 1 and 'Bạn có thể xem suất 10:00 IMAX.' in result['answer']
    stored = session.scalar(select(AIMessage).where(AIMessage.role == 'assistant'))
    assert stored.content == result['answer']
    assert result['sources'] == SHOWS and len(result['links']) == 2
    state = session.get(AIConversation, UUID(result['conversation_id'])).context
    assert [option['showtime_id'] for option in state['options']] == [80, 83]


def test_clarification_and_empty_results_never_call_composer(session, monkeypatch):
    from ai_service import replies
    monkeypatch.setattr(llm, 'plan', lambda *a: AssistantPlan(intent='get_showtimes'))
    monkeypatch.setattr(replies, 'structured', lambda *a, **k: pytest.fail('No facts to compose'))
    result = turn(session, 'Lịch chiếu?', provider='openai')
    assert result['status'] == 'needs_clarification'
    monkeypatch.setattr(CinemaReader, 'run', lambda *a: [])
    result = turn(session, 'Lịch chiếu Dune tại CGV Landmark 81 ngày mai', provider='openai')
    assert result['status'] == 'no_results'


def test_composition_receives_the_clock_of_the_selected_showtime(session, monkeypatch):
    from ai_service import replies
    first = turn(session, 'Lịch chiếu Dune tại CGV Landmark 81 ngày mai')
    monkeypatch.setattr(llm, 'plan', lambda *a: AssistantPlan(intent='get_ticket_prices'))

    def generate(_settings, schema, instructions, payload, **kwargs):
        assert payload['context']['selected_time'] == '14:00'
        return schema.model_validate(dict(sentences=[dict(source_id='price:1',
            text='Suất 14:00 có giá vé ghế Standard là 75,000 VND.')]))

    monkeypatch.setattr(replies, 'structured', generate)
    result = turn(session, 'Giá vé suất 14 giờ', previous=first['conversation_id'], provider='openai')
    assert 'Suất 14:00 có giá vé ghế Standard là 75,000 VND.' in result['answer']


def test_verified_hour_wording_is_rendered_as_the_canonical_clock(session, monkeypatch):
    from ai_service import replies
    first = turn(session, 'Lịch chiếu Dune tại CGV Landmark 81 ngày mai')
    monkeypatch.setattr(llm, 'plan', lambda *a: AssistantPlan(intent='get_ticket_prices'))
    monkeypatch.setattr(replies, 'structured', lambda _settings, schema, *a, **kw:
        schema.model_validate(draft('Giá vé suất 14 giờ cho ghế Standard là 75,000 VND.', 'price:1')))
    result = turn(session, 'Giá vé suất 14 giờ', previous=first['conversation_id'], provider='openai')
    assert 'Giá vé suất 14:00 cho ghế Standard là 75,000 VND.' in result['answer']


def test_clock_lookup_failure_returns_controlled_answer(session, monkeypatch):
    from fastapi import HTTPException

    def unavailable(*args, **kwargs):
        raise HTTPException(503, 'Cinema unavailable')

    monkeypatch.setattr(CinemaReader, 'run', unavailable)
    result = turn(session, 'Giá vé suất 14 giờ Dune tại CGV Landmark 81 ngày mai')
    assert result['status'] == 'tool_unavailable'
    assert result['links'] == []


def test_unresolved_search_name_is_kept_as_query(session, monkeypatch):
    monkeypatch.setattr(llm, 'plan', lambda *a: AssistantPlan(intent='search_films', context={'film_name': 'Dune'}))
    monkeypatch.setattr(CinemaReader, 'matches', lambda *a, **k: Matches(film_id=[], theater_id=[]))
    result = turn(session, 'Dune', provider='openai')
    assert result['status'] == 'ok' and result['context']['film_name'] == 'Dune'
    assert 'Dune' in result['answer']


def test_unresolved_recommendation_name_is_kept_in_owner_filters(session, monkeypatch):
    from ai_service import recommendations
    seen = []
    def owner_options(reader, context):
        seen.append(context.theater_name)
        return dict(answer='Chưa có suất.', status='no_results', sources=[], cards=[], missing_fields=[])
    monkeypatch.setattr(recommendations, 'recommend', owner_options)
    monkeypatch.setattr(llm, 'plan', lambda *a: AssistantPlan(intent='recommend',
        context={'theater_name': 'CGV', 'show_date': DAY}))
    turn(session, 'Gợi ý phim ở CGV ngày mai', provider='openai')
    assert seen == ['CGV']


def test_ambiguous_new_venue_cannot_reuse_old_clock_selection(session, monkeypatch):
    first = turn(session, 'Lịch chiếu Dune tại CGV Landmark 81 ngày mai')
    monkeypatch.setattr(CinemaReader, 'matches', lambda *a, **k: Matches(film_id=[], theater_id=[
        dict(id=2, name='CGV Landmark 81'), dict(id=3, name='CGV Crescent')]))
    result = turn(session, 'Giá vé suất 14 giờ ở CGV', previous=first['conversation_id'])
    assert result['status'] == 'needs_clarification'
    assert result['context']['theater_id'] is None and 'theater_id' in result['missing_fields']
    assert result['context']['showtime_id'] is None


@pytest.mark.parametrize('followup', ['Giá vé lúc 14:00', 'Giá vé suất 14 giờ'])
def test_recommendation_card_clocks_are_normalized(session, followup):
    first = turn(session, 'Lịch chiếu Dune tại CGV Landmark 81 ngày mai')
    conversation = session.get(AIConversation, UUID(first['conversation_id']))
    state = deepcopy(conversation.context)
    for option in state['options']:
        option['start_time'] += ':00'
    conversation.context = state
    session.commit()
    result = turn(session, followup, previous=first['conversation_id'])
    assert result['status'] == 'ok' and result['context']['showtime_id'] == 83


def test_pending_clock_survives_scope_clarification_and_keeps_options(session):
    previous = None
    for message in ['Giá vé suất 14 giờ', 'Dune', 'CGV Landmark 81', 'ngày mai']:
        result = turn(session, message, previous=previous)
        previous = result['conversation_id']
    assert result['status'] == 'ok' and result['context']['showtime_id'] == 83
    first_price = turn(session, 'Suất đầu giá vé bao nhiêu?', previous=previous)
    assert first_price['status'] == 'ok' and first_price['context']['showtime_id'] == 80


@pytest.mark.parametrize('text', ['Xem tại example.vn.', 'Có suất phù hợp.', 'Ghế trống: 81.', 'Giá vé 81đ.', 'Suất lúc 2 giờ.'])
def test_composer_rejects_hidden_schedule_and_name_digits_as_facts(monkeypatch, text):
    assert compose(monkeypatch, draft(text)) == 'Lịch chiếu dự phòng'


def test_showtime_composition_cannot_duplicate_a_previously_selected_time(monkeypatch):
    from ai_service import replies
    output = dict(sentences=[dict(source_id=s['id'], text='Có suất 10:00 IMAX.') for s in SHOWS])
    assert compose(monkeypatch, output, sources=SHOWS) == 'Lịch chiếu dự phòng'


def test_listing_truncation_notice_survives_successful_composition(session, monkeypatch):
    from ai_service import replies
    monkeypatch.setattr(llm, 'plan', lambda *a: AssistantPlan(intent='get_showing_films'))
    films = [dict(id='film:1', title='Dune', text='Dune', url='/movie/1', kind='film')]
    monkeypatch.setattr(CinemaReader, 'showing_films', lambda *a: (films, True), raising=False)
    monkeypatch.setattr(replies, 'structured', lambda _settings, schema, *a, **kw:
                        schema.model_validate(draft('Bạn có thể xem Dune.', 'film:1')))
    result = turn(session, 'Phim đang chiếu?', provider='openai')
    assert 'Bạn có thể xem Dune.' in result['answer']
    assert 'Đang hiển thị 1 phim đầu tiên' in result['answer']


def test_recommendation_cannot_swap_ticket_price_and_group_total(monkeypatch):
    sources = [dict(id='showtime:80', title='Dune', text='Dune, 10:00. Giá vé từ 75,000 VND; 2 vé từ 150,000 VND.',
                    url='/seat-selection/80', kind='live')]
    assert compose(monkeypatch, draft('Suất 10:00 giá vé từ 150,000 VND, 2 vé từ 75,000 VND.'),
                   sources=sources, intent='recommend') == 'Lịch chiếu dự phòng'


def test_unrelated_policy_question_does_not_parse_a_clock(session):
    result = turn(session, 'Rạp có chính sách mở cửa 25 giờ không?')
    assert result['status'] == 'no_evidence'


def test_six_second_planner_response_is_accepted_without_consuming_chat_budget(session, monkeypatch):
    import httpx
    elapsed = 0.0
    monkeypatch.setattr(chat, 'monotonic', lambda: elapsed)

    def slow_plan(config, *args):
        nonlocal elapsed
        wait = min(6, config.llm_timeout_seconds)
        elapsed += wait
        if wait < 6:
            raise httpx.ReadTimeout('Still generating a valid plan')
        return AssistantPlan(intent='get_showtimes')

    monkeypatch.setattr(llm, 'plan', slow_plan)
    result = turn(session, 'Lịch chiếu Dune tại CGV Landmark 81 ngày mai', provider='openai')
    assert result['status'] == 'ok' and result['mode'] == 'model_planned'
    assert elapsed == 6 and chat.CHAT_INFERENCE_BUDGET - elapsed >= 8
    assert result['links'][0]['url'] == '/seat-selection/80'


@pytest.mark.parametrize('error', [TimeoutError('sensitive upstream message'), ValueError('sensitive model output')])
def test_planner_failure_logs_type_without_question_or_sensitive_details(session, monkeypatch, caplog, error):
    def fail(*args):
        raise error
    monkeypatch.setattr(llm, 'plan', fail)
    monkeypatch.setattr(chat.logger, 'propagate', True)
    with caplog.at_level('WARNING', logger='cinema.ai'):
        result = turn(session, 'Lịch chiếu Dune tại CGV Landmark 81 ngày mai', provider='openai')
    assert result['mode'] == 'model_unavailable' and result['status'] == 'ok'
    assert 'planner_unavailable' in caplog.text and type(error).__name__ in caplog.text
    assert 'sensitive' not in caplog.text and 'Lịch chiếu Dune' not in caplog.text


def test_invalid_hour_in_title_does_not_fail_clock_parsing(session):
    assert chat.showtime_clock('gia ve phim 48 gio tai cgv hom nay') is None
    assert chat.showtime_clock('gia ve phim 48 gio suat 14h') == '14:00'
    result = turn(session, 'Giá vé phim 48 Giờ tại CGV Landmark 81 ngày mai')
    assert 'status' in result
