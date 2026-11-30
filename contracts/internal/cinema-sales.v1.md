# Cinema → Booking sales v1

Cinema owns theaters, rooms, physical seats, seat types/prices and showtimes. Booking owns availability/holds, orders, payment legacy and tickets. Booking never joins the five archived Cinema tables after ownership transfer.

Private APIs require `X-Service-Key` and are blocked at the public gateway. Origins are fixed configuration. Runtime Cinema connects only to its own PostgreSQL database. The one-shot migration profile alone receives the source credential.

## Publication protocol

For each showtime, Cinema assigns an increasing `sales_version`. The complete snapshot contains Catalog binding UUID and film version/format facts, room/theater facts, local date/times, status, declared seat count and every seat ID/name/type/status/Decimal price. Duplicate IDs/names, truncated seat maps, unsupported format facts, invalid intervals and capacity violations are rejected. See [JSON schemas](../cinema-sales/v1/import.schema.json).

Digest: SHA-256 of the validated model's JSON representation, recursively sorted keys, UTF-8, unescaped Unicode and compact separators. Decimal prices use their JSON strings. Producers persist the complete payload and digest; retries reuse that exact payload/version.

| Booking private route | Body | Required response |
| --- | --- | --- |
| `POST /internal/v1/sales/{id}/close` | `epoch` | Same epoch, `is_open=false` |
| `GET /internal/v1/sales/{id}/state` | Optional `seat_id` query | Epoch/version/open state; live hold, pending checkout, history, seat reference counts and booked IDs |
| `POST /internal/v1/sales/{id}/import` | `epoch`, `snapshot`, `digest` | Exact showtime/version/digest/epoch and `acknowledged=true` |
| `POST /internal/v1/sales/{id}/open` | `epoch`, `sales_version`, `digest` | Exact version/digest/epoch and `is_open=true` |

Epoch is monotonic across actions. Repeated commands are accepted only for the same action and immutable facts. A delayed open/import cannot overtake a newer close. Import is atomic, requires a closed gate and refuses new versions while live holds or unexpired pending checkouts remain. Open requires the acknowledged current configuration, future start, active room/show and sellable seats.

The Booking gate row serializes close/import/open against new holds and checkout. Closing disallows new/extended holds but allows existing valid holders to complete checkout at their published version/price. Import preserves schedule facts once any order exists and preserves booked seat identities. Old configurations and BookingDetail prices are immutable. Paid seats remain occupied across later versions. Payment callbacks, ticketing and order history use the order's local snapshot even when Cinema is unavailable.

## Durable administrative changes

Room, seat, showtime, and price changes return HTTP `202` with `operation_id`, status, phase, and message. Only `DONE` confirms completion. `GET /admin/cinema-operations` and `GET /admin/cinema-operations/{id}` expose permission-filtered progress, including `retry_count` and `next_retry_at`. Creation, reads, and manual recovery check live Identity permissions. An accepted job continues independently of the caller's session and stores only the actor ID.

The normal phase sequence is `CLOSING → DRAINING → APPLYING → PUBLISHING → CATALOG_FINALIZE → DONE`. Status may be `PENDING`, `WAITING`, `RETRY`, `NEEDS_ATTENTION`, `DONE`, or `FAILED`. A room has one active configuration operation. Room moves lock both rooms in ID order. A per-operation PostgreSQL session advisory lock spans phase commits and prevents concurrent execution of a job. Mutation and publication creation commit together. On restart, the worker resumes with the persisted payload, publications, and epochs.

An operation schedules up to five transient retries per phase at delays of 2, 4, 8, 16, and 32 seconds. Waiting for valid holds or pending checkout does not consume this budget. Exhaustion before the configuration commits fails the operation or starts Catalog compensation. After the configuration commits, retry exhaustion or a database integrity failure parks the operation in `NEEDS_ATTENTION` and keeps room ownership.

`POST /admin/cinema-operations/{id}/retry` resumes a parked operation under its original ID and phase. It requires the permission for that operation kind and returns `200` with the requeued operation. The worker resumes using the persisted publication and command epochs. If an OPEN response was lost and the show has since started, the worker persists a newer CLOSE epoch and awaits its acknowledgement. A configuration publication can then complete with sales closed. An explicit OPEN reports that sales can no longer be opened.

Booked or referenced seats cannot be removed or disabled, and showtimes with order history cannot be moved, retimed, or deleted. Deleting an eligible seat preserves the old seat ID and its type reference, omits it from future publications and active seat lists, and frees its room position and capacity for a new seat ID. Database exclusion and capacity guards protect against invalid concurrent writes.

## Catalog references

Binding states are `RESERVED`, `CONFIRMED`, and `RELEASED`. Cinema confirms with `cinema-showtime:{id}` after publication. It releases replaced or deleted references after the local change is sealed. A rejected unapplied operation with a persisted binding ID enters `COMPENSATING`, releases with `cinema-operation:{uuid}`, and becomes `FAILED`. If compensation cannot complete within its retry budget, the operation parks in `NEEDS_ATTENTION` and releases ownership of the room. Manual continuation retries only the sealed binding release. Catalog persists closure tombstones even if release arrives before a delayed bind. Released IDs cannot bind or confirm again. Grants and closures serialize on the binding ID, and film mutation and grants serialize on the film row.

## Public routing

Cinema: `/theaters*`, `/cinema-rooms*`, `/showtimes*`, `/seat-types*`, admin rooms/seats/showtimes/prices/operations/theaters. New theater/room creation is immediate because no published configuration references a new entity. `POST /admin/showtimes/{id}/sales/{close|open|publish}` uses the same durable job flow. Public schedule lists expose open sales; detail/history snapshots remain readable for closed/past shows.

`/seats*`, `/bookings*`, `/tickets*`, `/payment/*` remain in the source Booking/payment deployment. Gateway `/admin/catalog` aggregates Cinema and Catalog with the same bearer authorization and rejects incomplete responses. Cinema is optional for global gateway readiness so an outage does not suppress already-published Booking/payment/history operations.
