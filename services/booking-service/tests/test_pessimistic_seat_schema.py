from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError
import pytest


def test_hold_metadata_columns_exist(booking_store):
    columns = {c['name'] for c in inspect(booking_store).get_columns('seat_status')}
    assert {'hold_token', 'hold_by_user_id', 'hold_expired_at',
            'hold_configuration_digest', 'hold_attempt_id'} <= columns
    assert 'hold_token' in {c['name'] for c in inspect(booking_store).get_columns('bookings')}


def test_hold_requires_metadata_and_available_cannot_retain_it(booking_store):
    with booking_store.begin() as conn:
        conn.execute(text("""INSERT INTO seat_status(seat_id,showtime_id,status,created_at,updated_at,
            hold_token,hold_by_user_id,hold_expired_at,hold_configuration_digest)
            VALUES (1,1,'HOLD',now(),now(),'00000000-0000-0000-0000-000000000001',1,
                    now()+interval '10 minutes',:digest)"""), {'digest': 'a' * 64})
    with pytest.raises(IntegrityError), booking_store.begin() as conn:
        conn.execute(text("UPDATE seat_status SET status='AVAILABLE' WHERE seat_id=1"))
    with pytest.raises(IntegrityError), booking_store.begin() as conn:
        conn.execute(text("UPDATE seat_status SET hold_token=NULL WHERE seat_id=1"))


def test_booked_seat_cannot_be_released(booking_store):
    with booking_store.begin() as conn:
        conn.execute(text("""INSERT INTO seat_status(seat_id,showtime_id,status,created_at,updated_at)
            VALUES (1,1,'BOOKED',now(),now())"""))
    with pytest.raises(IntegrityError), booking_store.begin() as conn:
        conn.execute(text("UPDATE seat_status SET status='AVAILABLE' WHERE seat_id=1"))
