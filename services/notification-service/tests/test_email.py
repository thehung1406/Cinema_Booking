from html.parser import HTMLParser
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from notification_service.config import Settings
from notification_service.delivery import EmailData
from notification_service.email import build_message, send


@pytest.fixture
def email_data():
    return EmailData.model_validate({
        "to_email": "customer@example.com",
        "booking_detail": {
            "bookingId": 123,
            "fullName": "Nguyễn An",
            "filmTitle": "Phim cuối tuần",
            "theaterName": "Rạp trung tâm",
            "roomName": "Phòng 1",
            "showDate": "2026-12-04",
            "startTime": "20:00",
            "totalAmount": "185000.00",
            "seats": [{"seat_name": "A1"}, {"seat_name": "A2"}],
            "foodItems": [{"quantity": 1, "name": "Bắp & nước", "line_total": "55000.00"}],
        },
    })


def test_message_contains_text_fallback_and_html_ticket(email_data):
    message = build_message(email_data, SimpleNamespace(smtp_from="Cinema <tickets@example.com>"))

    assert message.get_content_type() == "multipart/alternative"
    assert message["To"] == "customer@example.com"
    assert message["Message-ID"] == "<cinema-booking-123-confirmation-v1@example.com>"
    plain = message.get_body(preferencelist=("plain",)).get_content()
    html = message.get_body(preferencelist=("html",)).get_content()
    assert "Phim cuối tuần" in plain
    assert "185000.00 VND" in plain
    for value in ("Nguyễn An", "Phim cuối tuần", "Rạp trung tâm", "Phòng 1", "2026-12-04", "20:00", "A1, A2", "185.000 ₫", "55.000 ₫", "Bắp &amp; nước"):
        assert value in html


def test_html_escapes_all_snapshot_text(email_data):
    detail = email_data.booking_detail
    for field in ("fullName", "filmTitle", "theaterName", "roomName", "showDate", "startTime"):
        setattr(detail, field, '<img src="x" onerror="alert(1)">')
    detail.seats[0].seat_name = "<script>alert(1)</script>"
    detail.foodItems[0].name = "<a href='https://example.com'>food</a>"
    message = build_message(email_data, SimpleNamespace(smtp_from="tickets@example.com"))
    html = message.get_body(preferencelist=("html",)).get_content()

    class Tags(HTMLParser):
        def __init__(self):
            super().__init__()
            self.names = []

        def handle_starttag(self, tag, attrs):
            self.names.append(tag)

    parser = Tags()
    parser.feed(html)
    assert not {"img", "script", "a"}.intersection(parser.names)
    assert "&lt;img" in html
    assert "&lt;script&gt;" in html
    assert "&lt;a href=" in html


def test_html_handles_missing_optional_fields_and_no_food(email_data):
    detail = email_data.booking_detail
    for field in ("fullName", "filmTitle", "theaterName", "roomName", "showDate", "startTime"):
        setattr(detail, field, None)
    detail.foodItems = []
    message = build_message(email_data, SimpleNamespace(smtp_from="tickets@example.com"))
    html = message.get_body(preferencelist=("html",)).get_content()

    assert "Xin chào bạn" in html
    assert "None" not in html
    assert "185.000 ₫" in html
    assert "A1, A2" in html


def test_smtp_uses_starttls_before_login_and_sends_html(email_data, monkeypatch):
    calls = []

    class SMTP:
        def __init__(self, host, port, timeout):
            calls.append(("connect", host, port, timeout))

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def starttls(self, context):
            calls.append("starttls")

        def login(self, username, password):
            calls.append(("login", username, password))

        def send_message(self, message):
            calls.append(("send", message.get_content_type()))
            return {}

    monkeypatch.setattr("notification_service.email.smtplib.SMTP", SMTP)
    settings = SimpleNamespace(
        smtp_host="smtp.gmail.com", smtp_port=587, smtp_timeout_seconds=10,
        smtp_tls=True, smtp_user="sender@example.com", smtp_password="test-only-password",
        smtp_from="Cinema <sender@example.com>",
    )

    send(email_data, settings)

    assert calls == [
        ("connect", "smtp.gmail.com", 587, 10),
        "starttls",
        ("login", "sender@example.com", "test-only-password"),
        ("send", "multipart/alternative"),
    ]


def test_smtp_auth_requires_tls_for_remote_hosts():
    with pytest.raises(ValidationError):
        Settings(
            database_url="sqlite://", smtp_host="smtp.gmail.com", smtp_port=587,
            smtp_user="a@example.com", smtp_password="secret", smtp_tls=False,
        )
    assert Settings(
        database_url="sqlite://", smtp_host="smtp.gmail.com", smtp_port=587,
        smtp_user="a@example.com", smtp_password="secret", smtp_tls=True,
    ).smtp_tls is True
    assert Settings(
        database_url="sqlite://", smtp_host="mailpit", smtp_port=1025,
        smtp_user="local", smtp_password="secret", smtp_tls=False,
    ).smtp_tls is False
