import pytest
from fastapi import HTTPException
from sqlalchemy.orm import Session
from cinema_service import service
from cinema_service.models import SeatType,Showtime
from test_cinema_protocol import seed


class StateOnly:
    def __init__(self,holds=0): self.holds=holds; self.calls=[]
    def state(self,show_id,seat_id=None):
        self.calls.append(show_id)
        return dict(live_holds=self.holds,pending_bookings=0,bookings=0,seat_references=0,booked_seat_ids=[])


def test_price_mutation_only_reads_booking_state_and_preserves_open(cinema_store):
    seed(cinema_store)
    with Session(cinema_store) as db:
        db.get(Showtime,1).sales_state='OPEN'; db.commit()
    peer=StateOnly()
    result=service.mutate(cinema_store,peer,'PRICE_UPDATE',dict(room_id=1,name='Standard',base_price='90000'),1,1)
    assert result['base_price']=='90000.00'
    assert peer.calls==[1]
    with Session(cinema_store) as db:
        assert db.get(SeatType,1).base_price==90000
        assert db.get(Showtime,1).sales_state=='OPEN'


def test_live_hold_blocks_configuration_change_without_changing_price(cinema_store):
    seed(cinema_store)
    with pytest.raises(HTTPException) as error:
        service.mutate(cinema_store,StateOnly(1),'PRICE_UPDATE',dict(room_id=1,name='Standard',base_price='90000'),1,1)
    assert error.value.status_code==409
    with Session(cinema_store) as db: assert db.get(SeatType,1).base_price==75000
