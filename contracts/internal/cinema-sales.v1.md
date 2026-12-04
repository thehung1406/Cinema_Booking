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
`is_open` is excluded. No sales version/control epoch remains; inventory ACK only confirms payload completeness.

## Explicit inventory and concurrent edits

Cinema creates a show CLOSED, sends SalesRead to Booking PUT
/internal/v1/sales/{id}/seat-inventory (Cinema/operator only), verifies ACK
showtime_id/seat_count/configuration_digest, then opens if sellable. The initializer
only inserts missing pairs; stale retries never update/delete existing rows or
claim this payload is the latest configuration. Price facts are not replicated.

OPEN/PUBLISH ensure inventory first; CLOSE stops new holds but existing orders
remain payable. Adding seats/moving shows seeds new IDs before reopening. Partial
failure keeps affected shows CLOSED, returning SEAT_INVENTORY_NOT_READY with
showtime_id/affected_showtime_ids. Admin POST
/admin/showtimes/{id}/seat-inventory/sync repairs without opening, including
past/CLOSED/zero-seat shows. Removed row IDs are retained but cannot be selected.

Booking uses PostgreSQL HOLD/token/deadline. It rereads Cinema outside write locks
then validates and finalizes the whole request. Provisional holds count in state
but cannot checkout. Compensation matches token AND attempt. State GET
/internal/v1/sales/{id}/state reads only Booking PostgreSQL, never Redis/Cinema.
Room locks and reference guards remain; no Booking write lock spans Cinema HTTP.
A hold in flight may linearize before CLOSE; one starting after committed CLOSE fails.

Operator GET /internal/v1/seat-inventories?after_id=0&limit=200 lists all non-deleted
shows, including CLOSED/past, as SalesRead items with has_more/next_after_id.
Each page includes total_showtimes and showtime_ids_sha256 from an independent
query of all nondeleted IDs. Backfill requires stable coverage matching collected
items and verifies both running APIs are frozen before apply. It uses this
increasing-ID cursor, not the future/open sales listing.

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
