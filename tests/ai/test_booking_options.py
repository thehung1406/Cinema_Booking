from datetime import date,timedelta
from sqlalchemy import create_engine
from sqlmodel import Session
from cinema_platform.sales_contracts import SalesRead


def test_budget_and_availability_are_applied_before_pagination(monkeypatch):
    from booking_service.schemas.options import BookingOptions
    from booking_service import options
    day=date.today()+timedelta(days=10)
    shows=[]
    for identifier,price in ((1,'500000'),(2,'50000'),(3,'60000')):
        shows.append(SalesRead(showtime_id=identifier,film_id=1,format_id=1,
            film=dict(id=1,title='Phim Hài',catalog_version=1,format_ids=[1],format_name='2D',genre='Hài',duration_minutes=100),
            room=dict(id=1,theater_id=1,name='Phòng 1',capacity=2,status='ACTIVE'),
            theater=dict(id=1,name='Rạp mẫu',address='Test',city='Hà Nội'),
            show_date=day,start_time='19:00',end_time='21:00',status='ACTIVE',is_open=True,seat_count=2,
            seats=[dict(id=i,seat_name=f'A{i}',seat_type_id=i,seat_type='Standard',status='ACTIVE',price=value)
                   for i,value in ((1,price),(2,'900000'))]))
    monkeypatch.setattr(options,'future_configs',lambda *a,**k:iter(shows))
    monkeypatch.setattr(options,'availability',lambda db,identifier,**kwargs:[{'seat_id':1,'status':'AVAILABLE'},{'seat_id':2,'status':'BOOKED'}])
    with Session(create_engine('sqlite://')) as db:
        response=options.discover(db,BookingOptions(show_date=day,genre='hai',budget_per_ticket='100000',limit=1))
        assert response['items'][0]['showtime_id']==2
        assert response['items'][0]['min_ticket_price']=='50000.00'
        assert response['has_more'] and response['next_offset']==1
        assert options.discover(db,BookingOptions(show_date=day,party_size=2))['items']==[]
