# Catalog v1

> **Ghi chú phiên bản:** Đã cập nhật theo thiết kế mục tiêu **#116** (bỏ `schedule_bindings`, `schedule_binding_closures`, `food_quotes`; code đang được triển khai từ bản M10).

Public contract: [OpenAPI](../openapi/catalog.v1.json). Gateway routes films/menu/admin films to Catalog, keeping Review routes before the general films rule. `GET /admin/catalog` is composed in the gateway from Cinema and Catalog; both owners independently check the same bearer with Identity.

Catalog owns seven business tables: `films`, `genres`, `formats`, `film_genres`, `film_formats`, `food_items`, `combo_items`. No runtime connection to another owner's DB is allowed.

## Film, format, and menu boundaries

- Film and format IDs are permanent business references; public delete soft-retires a film (`deleted_at`) rather than hard-deleting published IDs.
- Cinema queries Catalog over private HTTP to validate film/format metadata and release bounds when creating or editing a `Showtime`, instead of persisting `schedule_bindings` or closure tombstones in Catalog (`#116`).
- Booking queries Catalog over private HTTP at order creation to fetch current active `food_items` and `combo_items` prices/components (`Numeric(12,2)`), and stores immutable food/combo snapshots directly in `booking_food_items` (`#116`) instead of issuing temporary `food_quotes` rows.
- Menu edits in Catalog never mutate historical snapshots stored in `booking_food_items`.

## Private API

All private paths require a configured `X-Service-Key` (minimum 32 characters). Gateway blocks `/internal`. Auth uses current Identity introspection for admin actions, with no signing key in Catalog.

| Method/path | Input | Result |
| --- | --- | --- |
| POST `/internal/v1/films/batch` | `{ids:[...],include_retired:false}`, max 200 | Typed film facts, genres/formats/IDs; missing IDs omitted |
| POST `/internal/v1/films/search` | `{q,skip,limit,now_showing}` | Active film facts; literal escaped title search, max 200 |
| POST `/internal/v1/films/matches` | `{message}` | Case/accent-folded active title matches for the AI facade |
| GET `/internal/v1/food-items/resolve` | Selected item IDs | Active food/combo prices and component facts for Booking order creation |

HTTP adapters use a bounded timeout and fail closed.
