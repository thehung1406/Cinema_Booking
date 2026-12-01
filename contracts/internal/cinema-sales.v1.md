# Cinema → Booking sales v1

> **Ghi chú phiên bản:** Đã cập nhật theo thiết kế mục tiêu **#113** & **#117** (thêm `room_types`, bỏ `sales_publications`, `cinema_operations`, `cinema-worker`; chuyển sang kiểm tra HTTP đồng bộ; code đang được triển khai từ bản M10).

Cinema owns six business tables: `theaters`, `room_types` (`#113`), `cinema_rooms`, `seat_types`, `seats`, `showtimes`. Booking owns `bookings`, `tickets`, `booking_food_items`, and `seat_status` (plus transient holds in `booking-redis`). Neither service connects to the other's PostgreSQL database.

Private APIs require `X-Service-Key` and are blocked at the public gateway.

## Synchronous validation & acknowledgement (`#117`)

Instead of durable `cinema_operations` jobs, `sales_publications`, and `cinema-worker`:

1. Admin mutations (`/admin/theaters`, `/admin/room-types`, `/admin/rooms`, `/admin/seats`, `/admin/prices`, `/admin/showtimes`) execute synchronously and return the final HTTP status directly (or `409` on conflict) without `202` operation polling.
2. Before modifying or deleting an existing `Showtime`, `CinemaRoom`, `Seat`, or `SeatType` price that affects active sales, Cinema calls Booking synchronously over private HTTP to verify there are no `BOOKED` seats or active orders blocking the change.
3. `Showtime` keeps `sales_acknowledged` (`#117`, replacing `catalog_binding_id`) to record acknowledgement with Booking, while `cinema-service` validates film/format rules directly with `catalog-service` over HTTP.
4. Booked or order-referenced seats cannot be removed or disabled; showtimes with order history cannot be deleted or invalidated.

## Public routing

Cinema serves `/theaters*`, `/cinema-rooms*`, `/showtimes*`, `/seat-types*`, `/admin/room-types*`, `/admin/rooms*`, `/admin/showtimes*`, `/admin/prices*`, and `/admin/theaters*`. Gateway `/admin/catalog` aggregates Cinema and Catalog with the same bearer authorization.
