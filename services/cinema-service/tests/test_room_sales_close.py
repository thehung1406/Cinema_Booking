from datetime import timedelta
import pytest
from fastapi import HTTPException
from sqlalchemy.orm import Session
from cinema_service import service
from cinema_service.clients import RemoteFailure
from cinema_service.models import SeatType,Showtime
from test_cinema_protocol import seed,Peer


@pytest.mark.parametrize('failed_show_id',[1,2])
def test_room_edit_state_failure_rolls_back_every_affected_show(cinema_store,failed_show_id):
    seed(cinema_store)
    with Session(cinema_store) as db:
        first=db.get(Showtime,1); first.sales_state='OPEN'
        db.add(Showtime(film_id=first.film_id,format_id=first.format_id,room_id=first.room_id,
            show_date=first.show_date+timedelta(days=1),start_time=first.start_time,end_time=first.end_time,
            catalog_film_snapshot=first.catalog_film_snapshot,sales_state='OPEN'))
        db.commit()
    class FailingState(Peer):
        def state(self,show_id,seat_id=None):
            if show_id==failed_show_id: raise RemoteFailure(503,'Booking unavailable')
            return super().state(show_id,seat_id)
    with pytest.raises(HTTPException) as error:
        service.mutate(cinema_store,FailingState(),'PRICE_UPDATE',dict(room_id=1,name='Standard',base_price='90000'),1,1)
    assert error.value.status_code==503
    with Session(cinema_store) as db:
        assert db.get(SeatType,1).base_price==75000
        assert all(db.get(Showtime,i).sales_state=='OPEN' for i in (1,2))
