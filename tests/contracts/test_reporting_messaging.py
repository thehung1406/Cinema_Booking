from collections import defaultdict
from copy import deepcopy
import re

from cinema_platform.broker import OPTIONAL_PUBLIC_EVENTS
from scripts.dev.prepare_messaging import definitions, merge_definitions


def test_public_exchange_routes_only_saga_events_and_has_no_reporting_topology():
    proposed = definitions(defaultdict(lambda: "unused-test-password"))
    public = defaultdict(list)
    for binding in proposed["bindings"]:
        if (
            binding["vhost"] == "/cinema-public"
            and binding["source"] == "cinema.events.v1"
        ):
            public[binding["routing_key"]].append(binding["destination"])

    assert set(public) == {
        "PaymentCaptured.v1",
        "CheckoutCreated.v1",
        "BookingExpired.v1",
        "PaymentBookingResult.v1",
    }
    assert public["PaymentCaptured.v1"] == ["booking.payment.v1"]
    for event in ("CheckoutCreated.v1", "BookingExpired.v1", "PaymentBookingResult.v1"):
        assert public[event] == ["payment.booking.v1"]

    permitted_events = set()
    for topic in proposed["topic_permissions"]:
        if topic["vhost"] == "/cinema-public" and topic["exchange"] == "cinema.events.v1":
            match = re.fullmatch(r"\^\(([^)]+)\)\\\.v1\$", topic["write"])
            assert match is not None, f"Unexpected topic write regex: {topic['write']}"
            for kind in match.group(1).split("|"):
                event_type = f"{kind}.v1"
                assert re.fullmatch(topic["write"], event_type)
                permitted_events.add(event_type)
    assert permitted_events
    for event_type in permitted_events:
        assert event_type in public or event_type in OPTIONAL_PUBLIC_EVENTS

    assert not any("reporting" in q["name"] for q in proposed["queues"])
    assert not any("reporting" in u["name"] for u in proposed["users"])
    assert proposed["policies"] == []


def test_merge_removes_legacy_reporting_topology_and_preserves_existing_definitions():
    proposed = definitions(defaultdict(lambda: "unused-test-password"))
    current = deepcopy(proposed)
    existing_hash = current["users"][0]["password_hash"]
    proposed["users"][0]["password_hash"] = "new-hash-would-break-existing-users"

    current["users"].append({"name": "reporting-consumer", "password_hash": "old", "hashing_algorithm": "rabbit_password_hashing_sha256", "tags": []})
    current["users"].append({"name": "reporting-publisher-booking", "password_hash": "old", "hashing_algorithm": "rabbit_password_hashing_sha256", "tags": []})
    current["permissions"].append({"user": "reporting-consumer", "vhost": "/cinema-public", "configure": "^$", "read": ".*", "write": "^$"})
    current["queues"].append({"name": "reporting.bootstrap.v1", "vhost": "/cinema-public", "durable": True, "auto_delete": False, "arguments": {}})
    current["queues"].append({"name": "reporting.dead.v1", "vhost": "/cinema-public", "durable": True, "auto_delete": False, "arguments": {}})
    current["bindings"].append({
        "source": "cinema.events.v1",
        "vhost": "/cinema-public",
        "destination": "reporting.bootstrap.v1",
        "destination_type": "queue",
        "routing_key": "#",
        "arguments": {},
    })
    extra = {
        "source": "cinema.events.v1",
        "vhost": "/cinema-public",
        "destination": "existing.operator.queue",
        "destination_type": "queue",
        "routing_key": "#",
        "arguments": {},
    }
    current["bindings"].append(extra)
    current["policies"].append({"name": "reporting-bootstrap-dlx", "vhost": "/cinema-public", "pattern": "^reporting\\.bootstrap\\.v1$", "definition": {}})

    booking_topic = next(t for t in current["topic_permissions"] if t["user"] == "booking-publisher")
    booking_topic["write"] = r"^((BookingConfirmed|CheckoutCreated)\.v1|ReportFactChanged\.v1\.reporting-source:booking)$"
    extra_topic = {**booking_topic, "vhost": "/operator-vhost"}
    current["topic_permissions"].append(extra_topic)

    merged = merge_definitions(current, proposed)
    assert merged["users"][0]["password_hash"] == existing_hash
    assert not any(u["name"].startswith("reporting-") for u in merged["users"])
    assert not any(q["name"].startswith("reporting.") for q in merged["queues"])
    assert merged["policies"] == []
    assert extra in merged["bindings"]
    assert len(merged["bindings"]) == len(proposed["bindings"]) + 1
    assert extra_topic in merged["topic_permissions"]
    updated_topic = next(t for t in merged["topic_permissions"] if t["user"] == "booking-publisher" and t["vhost"] == "/cinema-public")
    assert "ReportFactChanged" not in updated_topic["write"]
    before_second_merge = deepcopy(merged)
    assert merge_definitions(merged, proposed) == before_second_merge
