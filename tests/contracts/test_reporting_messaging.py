from collections import defaultdict
from copy import deepcopy

from scripts.dev.prepare_messaging import definitions, merge_definitions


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
        for owner in ("booking", "payment", "catalog", "cinema", "review")
        for event in ("ReportFactChanged.v1", "ReportCheckpoint.v1")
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

    merged = merge_definitions(current, proposed)
    assert merged["users"][0]["password_hash"] == existing_hash
    assert len(merged["bindings"]) == len(proposed["bindings"]) + 1
    assert all(
        binding in merged["bindings"] for binding in proposed["bindings"] + [extra]
    )
    before_second_merge = deepcopy(merged)
    assert merge_definitions(merged, proposed) == before_second_merge
