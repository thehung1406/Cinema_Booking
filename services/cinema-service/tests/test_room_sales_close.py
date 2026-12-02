from datetime import time

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from cinema_service import service
from cinema_service.clients import RemoteFailure
from cinema_service.config import Settings
from cinema_service.main import create_app
from cinema_service.models import SeatType, Showtime
from test_cinema_protocol import seed


@pytest.mark.parametrize(
    ("failed_show_id", "expected_sales", "visible_show_ids"),
    [
        (1, [("CLOSING", 8), ("OPEN", 7), ("OPEN", 7)], [2, 3]),
        (2, [("CLOSED", 8), ("CLOSING", 8), ("OPEN", 7)], [3]),
    ],
)
def test_room_edit_close_failure_preserves_unattempted_shows(
    cinema_store, failed_show_id, expected_sales, visible_show_ids
):
    seed(cinema_store)
    with Session(cinema_store) as db:
        first = db.get(Showtime, 1)
        show_date = first.show_date
        first.sales_state = "OPEN"
        first.sales_version = 1
        first.sales_acknowledged = True
        first.control_epoch = 7
        for hour in (14, 16):
            db.add(
                Showtime(
                    film_id=first.film_id,
                    format_id=first.format_id,
                    room_id=first.room_id,
                    show_date=show_date,
                    start_time=time(hour),
                    end_time=time(hour + 2),
                    catalog_film_snapshot=first.catalog_film_snapshot,
                    sales_state="OPEN",
                    sales_version=1,
                    sales_acknowledged=True,
                    control_epoch=7,
                )
            )
        db.commit()

    class BookingPeer:
        def __init__(self):
            self.close_attempts = []

        def close(self, show_id, epoch):
            self.close_attempts.append((show_id, epoch))
            with Session(cinema_store) as db:
                show = db.get(Showtime, show_id)
                assert (show.sales_state, show.control_epoch) == ("CLOSING", epoch)
            if show_id == failed_show_id:
                raise RemoteFailure(503, "Lost close acknowledgement")

    peer = BookingPeer()
    with pytest.raises(HTTPException) as error:
        service.mutate(cinema_store, peer, "PRICE_SET", {"base_price": "90000"}, 1, 1)
    assert error.value.status_code == 503
    assert peer.close_attempts == [(show_id, 8) for show_id in range(1, failed_show_id + 1)]

    with Session(cinema_store) as db:
        shows = db.scalars(select(Showtime).order_by(Showtime.id)).all()
        assert [(show.sales_state, show.control_epoch) for show in shows] == expected_sales
        assert all(show.sales_version == 1 and show.sales_acknowledged for show in shows)
        assert db.get(SeatType, 1).base_price == 75000

    with TestClient(create_app(Settings(writes_enabled=True), engine=cinema_store)) as client:
        response = client.get(
            "/showtimes", params={"film_id": 101, "theater_id": 1, "date": show_date.isoformat()}
        )
        assert response.status_code == 200
        assert [show["id"] for show in response.json()] == visible_show_ids
