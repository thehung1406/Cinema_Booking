from booking_support import count_live_holds
"""Exercise both cutover race orders with real Cinema/Booking PostgreSQL and Redis."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from fastapi import HTTPException
from sqlalchemy.orm import Session as CinemaSession
from sqlmodel import Session
from booking_support import booking_store
from cinema_support import cinema_store
from booking_service import reservations, sales
from cinema_service import service
from cinema_service.models import SeatType, Showtime
from test_cinema_protocol import seed


@pytest.mark.parametrize('first',['cinema','hold'])
def test_live_price_edit_and_database_hold_have_safe_order(cinema_store,booking_store,monkeypatch,first):
    seed(cinema_store)
    with CinemaSession(cinema_store) as db:
        db.get(Showtime,1).sales_state='OPEN'
        db.commit()
    paused,resume=Event(),Event()
    reads=0
    def read(path,**params):
        nonlocal reads
        reads+=1
        with CinemaSession(cinema_store) as db:
            body=service.read_sales(db,1).model_dump(mode='json')
        # First case: edit commits after old read but before Lua. Second case:
        # Lua has stored the hold before Cinema asks Booking for current state.
        if reads==(1 if first=='cinema' else 2):
            paused.set()
            assert resume.wait(10)
        return body
    from booking_service.seat_inventory import sync_inventory
    with CinemaSession(cinema_store) as cinema_db, Session(booking_store) as db:
        sync_inventory(db, service.read_sales(cinema_db, 1))
        db.commit()
    monkeypatch.setattr(sales,'_read',read)
    class BookingPeer:
        def state(self,show_id,seat_id=None):
            with Session(booking_store) as db:
                return sales.stats(db,show_id,seat_id=seat_id)
    def hold():
        with Session(booking_store) as db:
            return reservations.hold(db,1,[1],1)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending=pool.submit(hold)
        assert paused.wait(10)
        try:
            if first=='hold':
                with pytest.raises(HTTPException) as exc:
                    service.mutate(cinema_store,BookingPeer(),'PRICE_UPDATE',
                        dict(room_id=1,name='Standard',base_price='90000'),1,1)
                assert exc.value.status_code==409
            else:
                service.mutate(cinema_store,BookingPeer(),'PRICE_UPDATE',
                    dict(room_id=1,name='Standard',base_price='90000'),1,1)
        finally:
            resume.set()
        if first=='cinema':
            with pytest.raises(HTTPException) as exc: pending.result(timeout=10)
            assert exc.value.status_code==409
            assert count_live_holds(booking_store,1)==0
        else:
            assert pending.result(timeout=10)[0]['status']=='HOLD'
            assert count_live_holds(booking_store,1)==1
    with CinemaSession(cinema_store) as db:
        assert db.get(SeatType,1).base_price==(90000 if first=='cinema' else 75000)
