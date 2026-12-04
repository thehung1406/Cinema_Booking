# Booking v1 — PostgreSQL pessimistic holds

Booking owns bookings, tickets, booking_food_items and explicit seat_status.
Physical ACTIVE/INACTIVE and sale eligibility remain Cinema facts; booking state
is AVAILABLE/HOLD/BOOKED. Missing inventory is HTTP 503, never implicit AVAILABLE.

## Holds

POST /seats/hold acquires the whole group or fails using short pessimistic
transactions. Each user/show group has a server hold_token, fixed deadline and
configuration digest. Default 600 seconds; adding seats/checkout never extends
it. A provisional hold_attempt_id protects Cinema reread and compensation; only
validated groups can checkout. Only their owner receives hold_token in availability.

POST /seats/release and DELETE /seats/showtime/{id}/cancel-hold require hold_token;
stale tokens release zero seats. Pending checkout must be cancelled via Booking.
Worker and per-request cleanup release expired holds, including ones without
checkout. Read cleanup commits per show before further dependency calls; frozen
availability/options return 503 rather than writing via GET.

## Checkout, payment, retries

POST /bookings requires holdToken for new orders and validates the exact owner,
seat set, digest and deadline. Booking/tickets/food/outbox commit together;
HTTP prefetch stays outside write locks. Without Idempotency-Key, derive the key
from show ID/token before dependencies. Committed retries return original creation
responses even after expiry/confirmation and during dependency outage.

The optional token schema is only for legacy replay: missing token may replay a
legacy NULL-token booking with matching explicit key/legacy request hash. New
requests without token are 422. Legacy no-key/no-token recovery uses history.

PaymentCaptured locks booking and seat rows, validates original token/deadline,
and transitions all HOLD to BOOKED together with order confirmation, ticket issue
and outbox. It does not insert missing rows or call Cinema/Redis. Missing ticket
inventory is a retryable integrity error; normal expired/conflicting holds return
REJECTED. Cancellation releases only its token in the same transaction. A browser
timeout is not proof of payment failure. Duplicate callbacks/second payments cannot
issue extra tickets or replace accepted_payment_id. Facts, sold seats, tickets and
permanent PaymentBookingResult evidence remain immutable; check-in is ISSUED→USED.

HTTP lock timeout/deadlock: 409 detail.code=SEAT_LOCK_BUSY with detail.message;
clients preserve body/token/key. MQ uses rollback/requeue, not HTTP errors.

[Architecture](../../docs/adr/0013-pessimistic-seat-locking.md) ·
[Cutover](../../docs/runbooks/pessimistic-seat-locking.md)
