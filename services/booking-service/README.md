# Booking Service

> **Ghi chú phiên bản:** Đã cập nhật theo thiết kế mục tiêu **#114**, **#115** & **#118** (4 thực thể chính: `Booking`, `Ticket` gộp `BookingDetail`, `BookingFoodItem`, `SeatStatus` chỉ còn `AVAILABLE|BOOKED` + `version`; giữ ghế tạm trên `booking-redis`; bỏ `reservations`, `booking_sales_gates`, và 6 bảng phụ/legacy; code đang được triển khai từ bản M10).

API `8087` sở hữu `bookings`, `tickets`, `booking_food_items`, `seat_status` trong PostgreSQL riêng cùng `booking-redis` cho giữ ghế tạm 10 phút (Lua script nguyên tử + TTL) và RabbitMQ outbox/consumer cho Payment saga.

- Khi tạo đơn, Booking kiểm tra giữ ghế trên `booking-redis`, đọc giá vé từ Cinema và món ăn từ Catalog rồi lưu snapshot vào `Ticket` (#114) và `BookingFoodItem`.
- Payment xử lý tại Payment Service (`8088`). Khi nhận `PaymentCaptured.v1`, Booking cập nhật `SeatStatus` (`AVAILABLE → BOOKED` kèm optimistic lock `version` + `UNIQUE(showtime_id, seat_id)`), chuyển `Booking` sang `CONFIRMED`, phát hành `Ticket` (`ISSUED`) và phát `PaymentBookingResult.v1`, `BookingConfirmed.v1`, `BookingConfirmationEmailRequested.v1`.

[Contract](../../contracts/internal/booking.v1.md), [cơ chế chống trùng ghế](../../docs/co-che-tranh-trung-lap-ghe.md), [cutover lịch sử M8](../../docs/runbooks/booking.md), [evidence M8](../../docs/migration/booking-phase.md), [ADR 0009 (Superseded)](../../docs/adr/0009-booking-store-and-immutable-checkout.md).

Kiểm tra đầy đủ:

```powershell
python scripts/dev/prepare_messaging.py --test
docker compose -p cinema-migration-tests -f infra/compose/compose.migration-tests.yml run --build --rm service-tests
```
