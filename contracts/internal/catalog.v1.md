# Catalog v1

Public contract: [OpenAPI](../openapi/catalog.v1.json). Gateway routes films/menu/admin films to Catalog, keeping Review routes before the general films rule. Film list/detail and menu retain the existing response shapes and slash redirects. `GET /admin/catalog` is composed in the gateway: Catalog supplies genres/formats/films, Cinema supplies theaters/rooms. Both owners independently check the same bearer with Identity; incomplete/unauthorized results are never returned as a successful partial catalog.

Catalog owns seven business tables: `films`, `genres`, `formats`, `film_genres`, `film_formats`, `food_items`, `combo_items`. No runtime connection to another owner's DB is allowed.

## Film and format lifecycle

Film and format IDs are permanent business references; public delete soft-retires a film (`deleted_at`) and does not hard-delete its row or published IDs.

Before updating (`PUT /admin/films/{film_id}`) or retiring (`DELETE /admin/films/{film_id}`) a film, Catalog queries Cinema over HTTP via `CATALOG_CINEMA_ORIGIN` (`GET /internal/v1/films/{film_id}/showtimes/references`) before acquiring the `Film` row lock in `catalog-db` (avoiding holding database row locks across network I/O). Catalog fails closed with `503` if `CATALOG_SERVICE_KEY` is unconfigured or if Cinema is unreachable, returns non-200, or returns an invalid payload. If Cinema reports conflicting showtime references, Catalog rejects the write with `409`: active showtimes cannot be retired, referenced formats cannot be removed, and `ACTIVE` showtimes cannot fall outside updated release dates or have a scheduled duration shorter than updated `duration_minutes`.

Before applying a new or changed showtime (`SHOW_CREATE`/`SHOW_UPDATE`), Cinema calls Catalog `POST /internal/v1/films/batch` (`include_retired: false`) to verify the film exists, supports the requested format, covers the `show_date` within `[release_date, end_date]`, and has sufficient scheduled duration, then snapshots the film facts locally. Cinema has no Catalog FK and never mirrors Catalog rows. Display edits do not mutate past showtime snapshots or booking history. Reports preserve current film labels through `POST /internal/v1/films/batch` while aggregating money once per film.

Because `schedule_bindings` is removed and there is no shared cross-DB lock between `catalog-db` and `cinema-db`, cross-service validation carries an explicit TOCTOU trade-off: a concurrent Cinema `SHOW_CREATE`/`SHOW_UPDATE` (`POST /internal/v1/films/batch`) and Catalog `PUT`/`DELETE /admin/films/{film_id}` (`GET /internal/v1/films/{film_id}/showtimes/references`) can both observe a valid state and commit concurrently without cross-DB serialization.

## Food quotes and money

`FoodService.quote` calls Catalog's stateless `POST /internal/v1/food-quotes`; Booking keeps ownership of `booking_food_items` and `Checkout.snapshot` (with no `food_quote_*` columns on `bookings`). Quote input is only item IDs and integer quantities (1–20, at most 50 selections, no duplicates). Only active items and complete, active, non-nested combos can be quoted. Catalog computes money with Decimal/Numeric(12,2); client prices do not determine the total. Current menu administration uses the existing `films.manage` Catalog permission, including `/admin/food-items` routes. Menu edits in Catalog never mutate historical snapshots stored in `booking_food_items`.

`POST /internal/v1/food-quotes` returns a stateless computed quote containing a fresh UUID `id`, `version=1`, VND currency, server-computed total, full line/name/price/component snapshot, item `catalog_version` values, and an aware UTC `expires_at` (default validity 120 seconds, configurable 30–600). Menu reads and quote computation take a shared Catalog transaction advisory lock and can run concurrently; menu edits take the exclusive lock on the same key to keep each snapshot coherent and increment the edited item's version. Catalog does not persist quotes (`food_quotes` was removed) and does not expose `GET /internal/v1/food-quotes/{id}`.

Booking requests a fresh quote server-to-server, validates returned IDs/quantities/total/currency and deadline, compares the client's overall total to server seat prices plus the quote, and checks expiry again before saving food snapshots (`booking_food_items` and `Checkout.snapshot`). A quote never extends the seat hold or supplies an authoritative seat price. Empty food selection needs no Catalog quote. Expired/invalid selections return 400/409/422. The Booking adapter returns 503 on dependency failures. Confirmation, history, and email use Booking's stored snapshots without calling Catalog.

## Private API

All private paths require a configured `X-Service-Key` (minimum 32 characters). Gateway blocks `/internal`; API/service credentials are never supplied by the browser. Auth uses current Identity introspection for admin/public quote actions, with no signing key in Catalog.

| Method/path | Input | Result |
| --- | --- | --- |
| POST `/internal/v1/films/batch` | `{ids:[...],include_retired:false}`, max 200 | Typed film facts, catalog_version, genres/formats/IDs; missing IDs omitted |
| POST `/internal/v1/films/search` | `{q,skip,limit,now_showing}` | Active film facts; literal escaped title search, max 200 |
| POST `/internal/v1/films/matches` | `{message}` | Case/accent-folded active title matches for the AI facade |
| POST `/internal/v1/food-quotes` | `{selections:[{food_item_id,quantity}]}` | Stateless computed quote snapshot above |
| GET `/internal/v1/migration/state` | — | `{writes_enabled}` |

HTTP adapters use a 5-second timeout and fail closed; transferred source archive tables are never fallback reads. AI search text is sent in JSON bodies, not URL queries. No payload/token/header logging. Runtime Catalog has only its DB credential and internal auth credential; backfill is a separate privileged job with temporary access to the source. Local HTTP is private Compose traffic; production TLS/mTLS/HA remain deployment work.
