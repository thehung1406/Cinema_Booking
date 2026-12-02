from unittest.mock import Mock, call

import pika
import pytest

from cinema_platform import broker
from cinema_platform.events import EventEnvelope


def event(event_type="BookingConfirmed.v1"):
    return EventEnvelope(
        event_type=event_type, producer="booking", aggregate_id="booking:1",
        aggregate_version=1, correlation_id="booking:1", data={},
    )


def connection(*channels):
    transport = Mock(spec=pika.BlockingConnection)
    transport.is_open = True
    transport.channel.side_effect = channels
    transport.close.side_effect = lambda: setattr(transport, "is_open", False)
    return transport


def channel():
    value = Mock(spec=pika.adapters.blocking_connection.BlockingChannel)
    value.is_open = True
    value.close.side_effect = lambda: setattr(value, "is_open", False)
    return value


@pytest.mark.parametrize(
    ("public_type", "expected_mandatory"),
    [
        ("PaymentCaptured.v1", True),
        ("BookingConfirmed.v1", False),
        ("ReviewChanged.v1", False),
        ("ReviewSentimentUpdated.v1", False),
    ],
)
def test_publisher_reuses_one_confirm_channel_per_destination(monkeypatch, public_type, expected_mandatory):
    public_channel, private_channel = channel(), channel()
    public, private = connection(public_channel), connection(private_channel)
    connect = Mock(side_effect=[public, private])
    monkeypatch.setattr(broker, "connect", connect)
    publisher = broker.Publisher("public-url", "notification-url")
    fact = event(public_type)
    email = event("BookingConfirmationEmailRequested.v1")

    publisher("public", fact)
    publisher("notification", email)
    publisher("public", fact)
    publisher("notification", email)

    assert connect.call_args_list == [call("public-url"), call("notification-url")]
    for transport, publishing_channel, envelope, exchange, routing_key, mandatory in [
        (public, public_channel, fact, broker.PUBLIC_EXCHANGE, public_type, expected_mandatory),
        (private, private_channel, email, broker.PRIVATE_EXCHANGE, email.event_type, True),
    ]:
        transport.channel.assert_called_once_with()
        publishing_channel.confirm_delivery.assert_called_once_with()
        assert publishing_channel.basic_publish.call_count == 2
        sent = publishing_channel.basic_publish.call_args.kwargs
        assert sent["exchange"] == exchange and sent["routing_key"] == routing_key
        assert sent["mandatory"] is mandatory and EventEnvelope.model_validate_json(sent["body"]) == envelope
        properties = sent["properties"]
        assert properties.content_type == "application/json" and properties.delivery_mode == 2
        assert properties.message_id == str(envelope.event_id) and properties.type == envelope.event_type
        assert properties.correlation_id == envelope.correlation_id

    publisher.service_connections()
    public.process_data_events.assert_called_once_with(time_limit=0)
    private.process_data_events.assert_called_once_with(time_limit=0)
    publisher.close()
    publisher.close()
    public.close.assert_called_once_with()
    private.close.assert_called_once_with()
    assert not publisher.connections and not publisher.channels


def test_closed_channel_reuses_connection_and_lost_connection_is_reopened(monkeypatch):
    first, second, third = channel(), channel(), channel()
    original, replacement = connection(first, second), connection(third)
    connect = Mock(side_effect=[original, replacement])
    monkeypatch.setattr(broker, "connect", connect)
    publisher = broker.Publisher("public-url", "notification-url")
    value = event()

    publisher("public", value)
    first.is_open = False
    second.basic_publish.side_effect = pika.exceptions.StreamLostError("connection dropped")
    with pytest.raises(pika.exceptions.StreamLostError):
        publisher("public", value)
    assert original.channel.call_count == 2 and connect.call_count == 1
    second.basic_publish.assert_called_once()
    original.close.assert_called_once()

    publisher("public", value)
    assert connect.call_count == 2
    third.confirm_delivery.assert_called_once_with()
    third.basic_publish.assert_called_once()


@pytest.mark.parametrize("failure", [pika.exceptions.NackError, pika.exceptions.UnroutableError])
def test_negative_confirm_propagates_and_keeps_the_healthy_channel(monkeypatch, failure):
    value = event()
    confirmed = channel()
    transport = connection(confirmed)
    monkeypatch.setattr(broker, "connect", Mock(return_value=transport))
    publisher = broker.Publisher("public-url", "notification-url")
    confirmed.basic_publish.side_effect = [failure([]), None]

    with pytest.raises(failure):
        publisher("public", value)
    confirmed.basic_publish.assert_called_once()
    publisher("public", value)

    transport.channel.assert_called_once_with()
    confirmed.confirm_delivery.assert_called_once_with()
    assert confirmed.basic_publish.call_count == 2


def test_failed_confirm_setup_cannot_leave_an_unconfirmed_channel_cached(monkeypatch):
    unconfirmed, confirmed = channel(), channel()
    original, replacement = connection(unconfirmed), connection(confirmed)
    monkeypatch.setattr(broker, "connect", Mock(side_effect=[original, replacement]))
    publisher = broker.Publisher("public-url", "notification-url")
    unconfirmed.confirm_delivery.side_effect = RuntimeError("setup interrupted")
    value = event()

    with pytest.raises(RuntimeError, match="setup interrupted"):
        publisher("public", value)
    unconfirmed.basic_publish.assert_not_called()
    publisher("public", value)
    original.close.assert_called_once_with()
    confirmed.confirm_delivery.assert_called_once_with()
    confirmed.basic_publish.assert_called_once()


def test_heartbeat_failure_discards_only_its_destination(monkeypatch):
    first, active_private, recovered = channel(), channel(), channel()
    stale, private, replacement = connection(first), connection(active_private), connection(recovered)
    connect = Mock(side_effect=[stale, private, replacement])
    monkeypatch.setattr(broker, "connect", connect)
    publisher = broker.Publisher("public-url", "notification-url")
    value = event()

    publisher("public", value)
    publisher("notification", value)
    stale.process_data_events.side_effect = pika.exceptions.StreamLostError("heartbeat expired")
    publisher.service_connections()
    stale.close.assert_called_once_with()
    private.process_data_events.assert_called_once_with(time_limit=0)
    publisher("notification", value)
    publisher("public", value)

    assert connect.call_args_list == [call("public-url"), call("notification-url"), call("public-url")]
    assert active_private.basic_publish.call_count == 2
    recovered.confirm_delivery.assert_called_once_with()
