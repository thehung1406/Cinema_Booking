# Cinema → Booking sales v1

Cinema owns theaters, room types, rooms, physical seats, seat types/prices and showtimes. Booking owns availability, holds, orders and tickets. Cinema publishes sales configurations synchronously over HTTP (#117).

Private APIs require `X-Service-Key` and are blocked at the public gateway. Origins are fixed configuration. Runtime Cinema connects only to its own PostgreSQL database. The one-shot migration profile alone receives the source credential.

## Publication protocol

For each showtime, Cinema assigns an increasing `sales_version`. The complete snapshot (`SalesSnapshot`) contains `showtime_id`, `sales_version`, `film_id`, `format_id`, `film` snapshot (`catalog_version`, `format_ids`, `format_name`, and film metadata), room/theater facts, local date/times, status, declared seat count and every seat ID/name/type/status/Decimal price. Duplicate IDs/names, truncated seat maps, unsupported format facts, invalid intervals and capacity violations are rejected. See [JSON schemas](../cinema-sales/v1/import.schema.json).

The digest is the SHA-256 hash of the validated model's JSON representation, with recursively sorted keys, UTF-8, unescaped Unicode and compact separators. Decimal prices use their JSON strings. Cinema rebuilds the payload and digest for the current `sales_version` from its own tables and the film snapshot on the showtime. Booking accepts a repeated import with the same showtime, version and digest.

| Booking private route | Body | Required response |
| --- | --- | --- |
| `POST /internal/v1/sales/{id}/close` | `epoch` | Same epoch, `is_open=false` |
| `GET /internal/v1/sales/{id}/state` | Optional `seat_id` query | Epoch, current version, installed digest, open state, live hold, pending checkout, history, seat reference counts and booked IDs |
| `POST /internal/v1/sales/{id}/import` | `epoch`, `snapshot`, `digest` | Exact showtime/version/digest/epoch and `acknowledged=true` |
| `POST /internal/v1/sales/{id}/open` | `epoch`, `sales_version`, `digest` | Exact version/digest/epoch and `is_open=true` |

Epoch is monotonic across actions. Repeated commands are accepted only for the same action and immutable facts. A delayed open/import cannot overtake a newer close. Import is atomic, requires a closed gate and refuses new versions while live holds or unexpired pending checkouts remain. Open requires the acknowledged current configuration, future start, active room/show and sellable seats.

The Booking gate row serializes close/import/open against new holds and checkout. Closing disallows new/extended holds but allows existing valid holders to complete checkout at their published version/price. Import preserves schedule facts once any order exists and preserves booked seat identities. Old configurations and BookingDetail prices are immutable. Paid seats remain occupied across later versions. Payment callbacks, ticketing and order history use the order's local snapshot even when Cinema is unavailable.

## Synchronous administrative changes

Cinema checks live Identity permissions and handles room, seat, showtime, price and sales changes within the request. The sales-changing endpoints return HTTP `200` on success, `409` for a conflict and `503` if a dependency is unavailable or its response cannot be verified.

1. Lock the affected rooms with `FOR UPDATE` and validate local constraints. Room moves acquire locks in ID order. PostgreSQL session advisory locks serialize Cinema changes across commits.
2. Advance and persist `control_epoch`, then call Booking `close` for affected showtimes. Once Booking confirms closure, call `state`. Active holds, pending checkouts, or a conflicting order or seat reference return `409` before the configuration edit. A showtime that has already been closed stays closed after a conflict.
3. Save the configuration in `cinema-db`, advance `sales_version`, and set `sales_acknowledged = FALSE` before committing. Build `SalesSnapshot` from the committed showtime, room, theater, seat and seat type data. Mark `sales_acknowledged = TRUE` after Booking acknowledges the exact import. Open sales for eligible showtimes and record `sales_state = OPEN` after Booking acknowledges the open.

The explicit `POST /admin/showtimes/{id}/sales/close` returns `200` once Booking acknowledges the close, including when live holds or pending checkouts remain. The `open` and `publish` actions use the same locking and Booking state checks as configuration changes. If import fails after the edit commits, Cinema returns `503` and the saved version awaits acknowledgement with sales closed in Booking. After the dependency recovers, use `open` or `publish` to rebuild and import the current version and open eligible sales. If only the open acknowledgement was lost, the next request fences the earlier command with a newer close before attempting to open again.

For price writes under `/admin/prices` and `/seat-types`, the gateway passes a deadline based on `GATEWAY_READ_TIMEOUT_SECONDS`, with time reserved for Cinema to release its locks and respond. Cinema stops starting new sale changes when its budget runs out and returns `503`. If the edit has yet to commit, retry the price write. Shows already closed stay closed. If the edit has committed, the deadline response tells the administrator to `publish` each unfinished showtime. For rooms whose sales checks routinely exceed the default deadline, an operator can increase `GATEWAY_READ_TIMEOUT_SECONDS` before retrying.

`GET /admin/showtimes` includes soft-deleted showtimes with `deletion_pending: true` until Booking acknowledges the cancelled version. Use `publish` on these rows to complete the deletion and clear them from the list.

For a showtime with `sales_version = 0`, use `publish` to create and import the first version. The admin page offers **Công bố** for this case.

Booking references protect seats against edits and deletions and showtimes against changes to their schedule or deletion. Deleting an eligible seat preserves the old seat ID and its type reference, omits it from future publications and active seat lists, and frees its room position and capacity for a new seat ID. Database exclusion and capacity guards protect against invalid concurrent writes.

## Catalog references

Before saving a new or changed showtime, Cinema calls Catalog `POST /internal/v1/films/batch` (`include_retired: false`) to verify that the film is active, supports `format_id`, covers `show_date` within `[release_date, end_date]`, and fits `duration_minutes`. Cinema saves the returned film facts in `catalog_film_snapshot`. Before updating or retiring a film, Catalog calls Cinema `GET /internal/v1/films/{film_id}/showtimes/references` (`X-Service-Key` caller `"catalog"`) and returns `503` if Cinema is unavailable or `409` if an active reference conflicts with the change.

For the #116 upgrade from snapshots containing `catalog_binding_id`, deploy compatible Cinema and Booking versions together. Both validate `SalesSnapshot` with `extra="forbid"`. Configure `"catalog"` in `CINEMA_CALLER_KEY_HASHES` to authorize reference checks. The [runtime runbook](../../docs/runbooks/final-runtime.md#nâng-cấp-cinema-sang-đồng-bộ) covers the subsequent `cinema_008` schema upgrade.

## Public routing

Cinema owns `/theaters*`, `/cinema-rooms*`, `/showtimes*`, `/seat-types*`, and the admin routes for theaters, room types, rooms, seats, showtimes and prices. Creating a theater or room returns `201`. Public schedule lists expose open sales, and detail/history snapshots remain readable for closed or past shows.

Booking owns `/seats*`, `/bookings*` and `/tickets*`. Payment owns `/payment/*`. Gateway `/admin/catalog` aggregates Cinema and Catalog with the same bearer authorization and rejects incomplete responses. Cinema is optional for global gateway readiness so Booking and Payment can serve existing orders during a Cinema outage.
