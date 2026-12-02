# Cinema sales reads v1 (#118)

Cinema owns theaters, rooms, seats, prices and showtimes. Booking owns orders,
immutable ticket facts and availability. Private routes require `X-Service-Key`
and are blocked at the public gateway. Each runtime accesses only its own DB.

## Live configuration

Only callers `booking` and `ai` can read Cinema:

- `GET /internal/v1/sales/{showtime_id}` returns [SalesRead](../cinema-sales/v1/read.schema.json), including `is_open`. Deleted shows return 404; closed or past shows remain readable by ID.
- `GET /internal/v1/sales` lists future, active, open shows, ordered by date, start time and ID. Filters: `film_id`, `theater_id`, `show_date`, `evening`, `start_after`, `start_before`; pagination: `offset` (0–10000), `limit` (1–200). Response: `items`, `has_more`, `next_offset`.

`GET /internal/v1/sales/candidates` returns sorted, distinct film IDs for future,
active, open shows in active rooms. It accepts `theater_id`, `show_date` and
`evening`, with the same caller allowlist. It does not load seat maps or use the
showtime pagination limit; Booking forwards it to AI and Review.

A configuration read takes the shared room advisory lock in namespace 7811, the same namespace
used exclusively by Cinema edits. The response includes the showtime's Catalog
film snapshot and current room/theater/seat/type/price facts. Each item is
consistent; a page is not a transaction-wide snapshot. Prices are decimal strings.
The configuration digest is SHA-256 of compact UTF-8 JSON with sorted keys,
unescaped Unicode, prices normalized to two decimal places and seats sorted by ID.
`is_open` is excluded. No sales version, epoch, publication or ACK remains.

## Holds and concurrent edits

Booking reads Cinema, validates the show/seat map, checks PostgreSQL, then holds
seats atomically with Redis Lua. It reads Cinema again and rechecks BOOKED seats.
A changed digest, closed show or failed second read rejects the hold. Compensation
releases only seats added by that attempt, with matching user and fixed deadline;
it preserves previously held seats. Dependency outage is 503; conflict is 409.

Cinema edits lock affected rooms in ID order, call Booking
`GET /internal/v1/sales/{id}/state` (optional `seat_id`), validate references and
save within one transaction. State reads only Booking PostgreSQL and Redis:
`live_holds`, `pending_bookings`, `bookings`, `seat_references`, `booked_seat_ids`.
It does not call Cinema. Holds are counted by showtime prefix, including seats
removed from a later configuration. Unavailable Booking/Redis returns 503 and
rolls back the edit; holds/pending orders or conflicting historical references
return 409. Booking makes no Cinema HTTP call while holding its write locks.

Public admin `sales/open` and `sales/close` change local Cinema state under the
same room lock. Open validates future, active, sellable configuration. `publish`
remains an alias for open; the UI shows Mở/Đóng. Close stops new holds; existing
orders can still be paid using their immutable Booking data. Failed edits do not
leave partially published state. Price writes retain the gateway deadline budget.

The old Booking close/import/open endpoints have been removed. New orders store
film/theater/room/date/time and seat name/type/price facts directly. History,
checkout, payment confirmation and issued tickets never consult current Cinema
prices. Payment uses the original hold owner/deadline, accepted payment ID and a
permanent deterministic PaymentBookingResult outbox record.

## Reporting and Catalog

Cinema exports current `config` facts keyed by showtime ID, including active seat
IDs. Booking exports historical order filters and accepted payment ID. Reporting
uses Cinema for capacity and Booking/Payment for paid revenue; legacy Booking
config facts cannot contribute capacity or duplicate revenue.

Cinema validates film formats/dates/duration through Catalog before schedule
writes. Catalog checks Cinema schedule references before conflicting film edits.
Cinema owns public schedule/admin configuration routes; Booking owns seats,
orders and tickets; Payment owns `/payment/*`. Cinema remains optional for global
readiness so existing orders can be served during its outage.

Deployment and rollback: [four-table cutover runbook](../../docs/runbooks/booking-four-tables.md).
