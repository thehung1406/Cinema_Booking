from datetime import datetime,timezone
import pytest
from pydantic import ValidationError
from cinema_platform.payment_contracts import CheckoutChanged


def test_checkout_replay_ignores_only_historical_sales_version():
    body=dict(booking_id=1,booking_version=1,amount='75000.00',currency='VND',
        deadline=datetime.now(timezone.utc),showtime_id=1)
    current=CheckoutChanged.model_validate(body)
    assert CheckoutChanged.model_validate({**body,'sales_version':4})==current
    with pytest.raises(ValidationError):
        CheckoutChanged.model_validate({**body,'sales_version':4,'unknown_field':'value'})
