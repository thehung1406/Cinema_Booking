# Booking v1 — Redis holds, optimistic locking & merged Ticket

> **Ghi chú phiên bản:** Đã cập nhật theo **#114**, **#115** & **#118** (gộp `booking_details` vào `tickets`, chuyển giữ ghế tạm sang `booking-redis`, bỏ `reservations`, `booking_sales_gates`, và 6 bảng phụ/legacy).

Booking owns four business tables in PostgreSQL: `bookings`, `tickets` (merged with `booking_details` per `#114`), `booking_food_items`, and `seat_status` (`#115`, `#118`), plus transient 10-minute seat holds in `booking-redis`.

Runtime imports only owned ORM models, shared messaging/auth infrastructure, and wire schemas. Identity contacts/introspection, Catalog film/food lookups, and Cinema showtime/seat reads use private HTTP APIs.

## Transient Redis holds & `SeatStatus` (`#115`)

- **10-minute temporary holds:** Stored in `booking-redis` with TTL (`BOOKING_HOLD_SECONDS=600`) and updated atomically via a Redis **Lua script**. One request checks all requested seats and either acquires the entire set for `user_id` or rejects with `409`. Expired holds disappear automatically via Redis TTL.
- **`seat_status` in PostgreSQL:** Stores only durable statuses `AVAILABLE | BOOKED`, optimistic lock `version: int`, and `UNIQUE (showtime_id, seat_id)`. Columns `reservation_id`, `hold_by_user_id`, and `hold_expired_at` are removed (`#115`, `#118`).

## Order creation (`POST /bookings`) & Ticket snapshot (`#114`)

- Booking verifies active holds in `booking-redis` for the authenticated user, validates `SeatStatus` is not `BOOKED` in PostgreSQL, resolves current seat prices from Cinema and active food/combo facts from Catalog, and verifies server-computed totals (`Decimal`/`Numeric(12,2)`).
- Order creation writes `bookings` (`PENDING` with `expires_at`), `tickets` (including seat/price snapshot fields merged from `booking_details` per `#114`), `booking_food_items` (menu/combo snapshots), and outbox `CheckoutCreated.v1` atomically in one transaction.
- Public outbox events (`CheckoutCreated.v1`, `BookingExpired.v1`, `BookingConfirmed.v1`, `PaymentBookingResult.v1`, `BookingConfirmationEmailRequested.v1`) carry `booking_id` and `booking_version` without `reservation_id`.

## Payment confirmation & check-in

- On `PaymentCaptured.v1`, Booking locks the `Booking` row, checks it is still payable (`PENDING`, unexpired), updates `SeatStatus` from `AVAILABLE` to `BOOKED` using optimistic lock `version` + `UNIQUE (showtime_id, seat_id)`, updates `bookings.status = CONFIRMED` and `tickets.status = ISSUED`, and emits `PaymentBookingResult.v1`, `BookingConfirmed.v1`, and `BookingConfirmationEmailRequested.v1`.
- Duplicate or late `PaymentCaptured.v1` for an expired/cancelled booking or conflicting `SeatStatus` returns `PaymentBookingResult.v1` with `REJECTED` without issuing duplicate tickets.
- Check-in (`POST /tickets/{ticket_code}/check-in`) requires `tickets.check_in` and transitions `ISSUED -> USED` once.

## Lưu trữ bốn bảng (#118)

Booking lưu film_id, theater_id/name, room_name, show_date/start_time, checkout_digest,
idempotency_key/request_hash và accepted_payment_id trên đơn; vé giữ seat_name/type/price.
Lịch sử, checkout cũ và xác nhận payment không gọi Cinema. Retry cùng key/nội dung
trả response tạo đơn ban đầu dù đơn đã confirmed/expired. Payment ID chỉ được chấp
nhận một lần; PaymentBookingResult.v1 có ID xác định được giữ vĩnh viễn trong outbox.
Trigger cấm sửa facts và payload kết quả, xóa vé hoặc giải phóng BOOKED.

[Kiến trúc](../../docs/adr/0012-booking-four-tables.md) · [Cutover/rollback](../../docs/runbooks/booking-four-tables.md)
