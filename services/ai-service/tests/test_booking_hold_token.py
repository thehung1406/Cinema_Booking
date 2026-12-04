from types import SimpleNamespace
import httpx
import pytest
from fastapi import HTTPException
from ai_service.booking_tools import BookingTools, CheckoutRequest


def test_checkout_forwards_server_hold_token():
    token = '00000000-0000-0000-0000-000000000001'
    def owner(request):
        import json
        assert json.loads(request.content)['holdToken'] == token
        return httpx.Response(201, json=dict(bookingId=1, userId=7, expiresAt='2030-01-01T00:00:00Z'))
    body = CheckoutRequest.model_validate(dict(showtime_id=1, hold_token=token, total_amount='75000',
        seats=[dict(seat_id=1, price='75000')], food_items=[]))
    with httpx.Client(transport=httpx.MockTransport(owner)) as http:
        tools = BookingTools(http, SimpleNamespace(booking_origin='http://booking'), 7, 'Bearer test')
        assert tools.checkout(body, 'test-key').bookingId == 1


def test_retryable_seat_lock_code_survives_ai_boundary():
    detail = dict(code='SEAT_LOCK_BUSY', message='Thử lại')
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(409, json=dict(detail=detail)))) as http:
        tools = BookingTools(http, SimpleNamespace(booking_origin='http://booking'), 7, 'Bearer test')
        with pytest.raises(HTTPException) as exc:
            tools._request('http://booking', 'POST', '/bookings', payload={})
        assert exc.value.detail == detail
