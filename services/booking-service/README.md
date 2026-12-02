# Booking Service

> **Ghi chú phiên bản:** Đã cập nhật theo **#114**, **#115** & **#118** (4 thực thể chính: `Booking`, `Ticket` gộp `BookingDetail`, `BookingFoodItem`, `SeatStatus` chỉ còn `AVAILABLE|BOOKED` + `version`; giữ ghế tạm trên `booking-redis`; bỏ `reservations`, `booking_sales_gates`, và 6 bảng phụ/legacy).

API `8087` sở hữu `bookings`, `tickets`, `booking_food_items`, `seat_status` trong PostgreSQL riêng cùng `booking-redis` cho giữ ghế tạm 10 phút (Lua script nguyên tử + TTL) và RabbitMQ outbox/consumer cho Payment saga.

- Khi tạo đơn, Booking kiểm tra giữ ghế trên `booking-redis`, đọc giá vé từ Cinema và món ăn từ Catalog rồi lưu snapshot vào `Ticket` (#114) và `BookingFoodItem`.
- Payment xử lý tại Payment Service (`8088`). Khi nhận `PaymentCaptured.v1`, Booking cập nhật `SeatStatus` (`AVAILABLE → BOOKED` kèm optimistic lock `version` + `UNIQUE(showtime_id, seat_id)`), chuyển `Booking` sang `CONFIRMED`, phát hành `Ticket` (`ISSUED`) và phát `PaymentBookingResult.v1`, `BookingConfirmed.v1`, `BookingConfirmationEmailRequested.v1`.

[Contract](../../contracts/internal/booking.v1.md), [cơ chế chống trùng ghế](../../docs/co-che-tranh-trung-lap-ghe.md), [cutover lịch sử M8](../../docs/runbooks/booking.md), [evidence M8](../../docs/migration/booking-phase.md), [ADR 0009 (Superseded)](../../docs/adr/0009-booking-store-and-immutable-checkout.md).

Kiểm tra đầy đủ:

```powershell
python scripts/dev/prepare_messaging.py --test
docker compose -p cinema-migration-tests -f infra/compose/compose.migration-tests.yml run --build --rm service-tests
```

## Lưu trữ bốn bảng (#118)

Booking lưu film_id, theater_id/name, room_name, show_date/start_time, checkout_digest,
idempotency_key/request_hash và accepted_payment_id trên đơn; vé giữ seat_name/type/price.
Lịch sử, checkout cũ và xác nhận payment không gọi Cinema. Retry cùng key/nội dung
trả response tạo đơn ban đầu dù đơn đã confirmed/expired. Payment ID chỉ được chấp
nhận một lần; PaymentBookingResult.v1 có ID xác định được giữ vĩnh viễn trong outbox.
Trigger cấm sửa facts và payload kết quả, xóa vé hoặc giải phóng BOOKED.

[Kiến trúc](../../docs/adr/0012-booking-four-tables.md) · [Cutover/rollback](../../docs/runbooks/booking-four-tables.md)
