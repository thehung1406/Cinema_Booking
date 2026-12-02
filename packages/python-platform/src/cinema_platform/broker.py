"""AMQP transport. Topology/permissions are provisioned separately from services."""

import pika

from .events import EventEnvelope

PUBLIC_EXCHANGE = "cinema.events.v1"
PRIVATE_EXCHANGE = "cinema.notifications.v1"
EMAIL_QUEUE = "notification.email.v1"
DEAD_QUEUE = "notification.email.dead.v1"

# Public domain fact broadcasts without a required subscriber after #120; saga/notification events stay mandatory=True.
OPTIONAL_PUBLIC_EVENTS = frozenset({
    "BookingConfirmed.v1",
    "ReviewChanged.v1",
    "ReviewSentimentUpdated.v1",
})


def connect(url):
    params = pika.URLParameters(url)
    params.heartbeat = 30
    params.socket_timeout = 5
    params.stack_timeout = 10
    params.blocked_connection_timeout = 5
    params.connection_attempts = 1
    return pika.BlockingConnection(params)


class Publisher:
    def __init__(self, public_url: str, notification_url: str):
        self.urls = {"public": public_url, "notification": notification_url}
        self.connections = {}
        self.channels = {}

    def _channel(self, destination):
        connection = self.connections.get(destination)
        if connection is None or not connection.is_open:
            self._close_connection(destination)
            connection = connect(self.urls[destination])
            self.connections[destination] = connection
        channel = self.channels.get(destination)
        if channel is None or not channel.is_open:
            channel = connection.channel()
            try:
                channel.confirm_delivery()
            except Exception:
                self._close_connection(destination)
                raise
            self.channels[destination] = channel
        return channel

    def __call__(self, destination: str, event: EventEnvelope):
        routing_key = event.event_type
        mandatory = not (destination == "public" and event.event_type in OPTIONAL_PUBLIC_EVENTS)
        try:
            self._channel(destination).basic_publish(
                exchange=PUBLIC_EXCHANGE if destination == "public" else PRIVATE_EXCHANGE,
                routing_key=routing_key,
                body=event.model_dump_json().encode(),
                mandatory=mandatory,
                properties=pika.BasicProperties(
                    content_type="application/json", delivery_mode=2,
                    message_id=str(event.event_id), type=event.event_type,
                    correlation_id=event.correlation_id,
                ),
            )
        except (pika.exceptions.NackError, pika.exceptions.UnroutableError):
            raise
        except (pika.exceptions.AMQPConnectionError, OSError):
            self._close_connection(destination)
            raise
        except pika.exceptions.AMQPChannelError:
            self._close_channel(destination)
            raise

    def service_connections(self):
        """Pump heartbeats for every cached destination on the relay's thread."""
        for destination, connection in list(self.connections.items()):
            try:
                if connection.is_open:
                    connection.process_data_events(time_limit=0)
            except (pika.exceptions.AMQPError, OSError):
                self._close_connection(destination)
                continue
            if not connection.is_open:
                self._close_connection(destination)

    def _close_channel(self, destination):
        channel = self.channels.pop(destination, None)
        if channel is not None and channel.is_open:
            try:
                channel.close()
            except (pika.exceptions.AMQPError, OSError):
                self._close_connection(destination)

    def _close_connection(self, destination):
        self.channels.pop(destination, None)
        connection = self.connections.pop(destination, None)
        if connection is not None and connection.is_open:
            try:
                connection.close()
            except (pika.exceptions.AMQPError, OSError):
                pass

    def close(self):
        for destination in list(self.connections):
            self._close_connection(destination)
