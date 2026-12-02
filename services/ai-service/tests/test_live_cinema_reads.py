from datetime import date,timedelta
from types import SimpleNamespace
import httpx
import pytest
from ai_service.read_client import ReadSession


@pytest.mark.parametrize('opened',[True,False])
@pytest.mark.parametrize('past',[True,False])
def test_prices_come_directly_from_cinema_without_booking(opened, past):
    config=dict(showtime_id=1,film_id=101,format_id=201,
        film=dict(id=101,title='Film',catalog_version=1,format_ids=[201],format_name='2D'),
        theater=dict(id=1,name='Cinema',address='Test',city='Test'),
        room=dict(id=1,theater_id=1,name='Room',capacity=1,status='ACTIVE'),
        show_date=(date.today()+timedelta(days=-1 if past else 3)).isoformat(),start_time='18:00:00',end_time='20:00:00',
        status='ACTIVE',is_open=opened,seat_count=1,
        seats=[dict(id=1,seat_name='A1',seat_type_id=1,seat_type='VIP',price='90000.00',status='ACTIVE')])
    calls=[]
    def owner(request):
        calls.append(str(request.url))
        assert request.url.host=='cinema'
        assert request.url.path=='/internal/v1/sales/1'
        return httpx.Response(200,json=config)
    settings=SimpleNamespace(service_key='test-'+'x'*32,cinema_origin='http://cinema',booking_origin='http://booking')
    with httpx.Client(transport=httpx.MockTransport(owner)) as http:
        reader=ReadSession(http,settings)
        result=reader.direct('tool',dict(call=dict(name='get_ticket_prices',context=dict(showtime_id=1)),evening=False))
    assert len(calls)==1
    assert bool(result) is (opened and not past)
    if opened and not past:
        assert '90,000' in result[0]['text']
        assert result[0]['url']=='/seat-selection/1'
