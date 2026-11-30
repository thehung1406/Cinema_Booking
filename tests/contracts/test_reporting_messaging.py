from collections import defaultdict
from copy import deepcopy
import re

from scripts.dev.prepare_messaging import definitions, merge_definitions

OWNERS = ("booking", "payment", "catalog", "cinema", "review")
REPORTING_TYPES = ("ReportFactChanged.v1", "ReportCheckpoint.v1", "ReportHeartbeat.v1")


def test_reporting_routes_and_saga_routes_are_exact():
    proposed = definitions(defaultdict(lambda: "unused-test-password"))
    public = defaultdict(list)
    for binding in proposed["bindings"]:
        if (
            binding["vhost"] == "/cinema-public"
            and binding["source"] == "cinema.events.v1"
        ):
            public[binding["routing_key"]].append(binding["destination"])

    expected = {
        f"{event}.reporting-source:{owner}"
        for owner in OWNERS
        for event in REPORTING_TYPES
    } | {"BookingConfirmed.v1", "ReviewChanged.v1", "ReviewSentimentUpdated.v1"}
    assert {
        route
        for route, queues in public.items()
        if queues == ["reporting.bootstrap.v1"]
    } == expected
    assert set(public) == expected | {
        "PaymentCaptured.v1",
        "CheckoutCreated.v1",
        "BookingExpired.v1",
        "PaymentBookingResult.v1",
    }
    assert public["PaymentCaptured.v1"] == ["booking.payment.v1"]
    for event in ("CheckoutCreated.v1", "BookingExpired.v1", "PaymentBookingResult.v1"):
        assert public[event] == ["payment.booking.v1"]


def test_only_dedicated_reporting_publishers_have_owner_heartbeat_permissions():
    proposed = definitions(defaultdict(lambda: "unused-test-password"))
    rules = {item["user"]: item["write"] for item in proposed["topic_permissions"]}
    for owner in OWNERS:
        for other_owner in OWNERS:
            for event in REPORTING_TYPES:
                route = f"{event}.reporting-source:{other_owner}"
                assert bool(
                    re.fullmatch(rules[f"reporting-publisher-{owner}"], route)
                ) == (owner == other_owner)
    for user, owner in (
        ("booking-publisher", "booking"),
        ("payment-saga", "payment"),
        ("review-publisher", "review"),
    ):
        assert re.fullmatch(
            rules[user], f"ReportCheckpoint.v1.reporting-source:{owner}"
        )
        assert not re.fullmatch(
            rules[user], f"ReportHeartbeat.v1.reporting-source:{owner}"
        )


def test_merge_removes_obsolete_reporting_bindings_and_preserves_existing_definitions():
    proposed = definitions(defaultdict(lambda: "unused-test-password"))
    current = deepcopy(proposed)
    existing_hash = current["users"][0]["password_hash"]
    proposed["users"][0]["password_hash"] = "new-hash-would-break-existing-users"
    reporting_pair = {
        "source": "cinema.events.v1",
        "vhost": "/cinema-public",
        "destination": "reporting.bootstrap.v1",
        "destination_type": "queue",
        "arguments": {},
    }
    extra = {
        **reporting_pair,
        "destination": "existing.operator.queue",
        "routing_key": "#",
    }
    current["bindings"].extend(
        [
            {**reporting_pair, "routing_key": "#"},
            {**reporting_pair, "routing_key": "PaymentCaptured.v1"},
            extra,
        ]
    )
    (missing,) = [
        binding
        for binding in current["bindings"]
        if binding["routing_key"] == "BookingConfirmed.v1"
    ]
    current["bindings"].remove(missing)
    current["bindings"] = [
        binding
        for binding in current["bindings"]
        if not binding["routing_key"].startswith("ReportHeartbeat.v1.")
    ]
    managed_topic = next(
        topic
        for topic in current["topic_permissions"]
        if topic["user"] == "reporting-publisher-booking"
    )
    managed_topic["write"] = managed_topic["write"].replace("|Heartbeat", "")
    legacy_topic = next(
        topic
        for topic in current["topic_permissions"]
        if topic["user"] == "booking-publisher"
    )
    legacy_topic["write"] = r"^BookingConfirmed\.v1$"
    extra_topic = {**managed_topic, "vhost": "/operator-vhost"}
    current["topic_permissions"].append(extra_topic)

    merged = merge_definitions(current, proposed)
    assert merged["users"][0]["password_hash"] == existing_hash
    assert len(merged["bindings"]) == len(proposed["bindings"]) + 1
    assert all(
        binding in merged["bindings"] for binding in proposed["bindings"] + [extra]
    )
    assert managed_topic in proposed["topic_permissions"]
    assert legacy_topic["write"] == r"^BookingConfirmed\.v1$"
    assert extra_topic in merged["topic_permissions"]
    assert len(merged["topic_permissions"]) == len(proposed["topic_permissions"]) + 1
    before_second_merge = deepcopy(merged)
    assert merge_definitions(merged, proposed) == before_second_merge
