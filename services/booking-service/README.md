# Booking Service

Booking owns bookings, tickets, booking_food_items and explicit seat_status rows
in PostgreSQL. Pessimistic row locks protect short transactions; fixed deadlines
(default 600 seconds) and owner tokens protect the payment window. Redis is no
longer a Booking dependency. Missing inventory fails closed instead of AVAILABLE.

Cinema seeds inventory before opening a show. Existing expiry worker also releases
holds without checkout; cancellation releases immediately. Confirmation books
seats and issues tickets/outbox atomically. Historical facts and payment result
records remain immutable; history/payment do not call Cinema for current prices.

[Contract](../../contracts/internal/booking.v1.md) ·
[ADR](../../docs/adr/0013-pessimistic-seat-locking.md) ·
[Migration/backfill](../../docs/runbooks/pessimistic-seat-locking.md)

Full isolated regression:

```powershell
python scripts/dev/prepare_messaging.py --test
docker compose -p cinema-migration-tests -f infra/compose/compose.migration-tests.yml run --build --rm service-tests
```
