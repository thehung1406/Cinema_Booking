from datetime import date,timedelta
from sqlalchemy.orm import Session
from cinema_service import service
from cinema_service.models import SeatType
from test_cinema_protocol import seed
from test_live_sales_mutations import StateOnly


def test_price_change_is_immediately_visible_without_publication_or_ack(cinema_store):
    seed(cinema_store)
    peer=StateOnly()
    with Session(cinema_store) as db:
        assert service.read_sales(db,1).seats[0].price==75000
    service.mutate(cinema_store,peer,'PRICE_UPDATE',dict(room_id=1,name='Standard',base_price='90000'),1,1)
    with Session(cinema_store) as db:
        assert service.read_sales(db,1).seats[0].price==90000
    assert peer.calls==[1]
