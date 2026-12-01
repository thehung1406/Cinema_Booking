# Cơ chế chống trùng ghế

> **Ghi chú phiên bản:** Mô tả cơ chế chính thức sau `#114`, `#115` và `#118`: tách giữ ghế tạm thời sang Redis Lua nguyên tử (`booking-redis`) và giữ trạng thái sở hữu bền vững trên PostgreSQL `seat_status` (`AVAILABLE | BOOKED` + `version` optimistic lock). Đã gỡ bỏ hoàn toàn bảng `reservations`, `booking_sales_gates`, trường `reservation_id` và các cột `hold_by_user_id`, `hold_expired_at`.

Booking Service tách rõ **giữ ghế tạm thời** (trên Redis `booking-redis`) và **trạng thái sở hữu ghế bền vững** (trên PostgreSQL `seat_status`). Mỗi ghế là duy nhất trong phạm vi một suất chiếu thông qua ràng buộc `UNIQUE (showtime_id, seat_id)`.

## Kiến trúc dữ liệu chống trùng ghế

- **Giữ ghế tạm thời (10 phút — Redis `booking-redis`):**
  - Key ghế `hold:{showtime_id}:{seat_id}` lưu `{user_id}|{sales_version}|{expires_ms}|{expires_iso}` với TTL `BOOKING_HOLD_SECONDS` (mặc định `600` giây, `PXAT`).
  - Key chỉ mục theo user `hold_user:{showtime_id}:{user_id}` lưu `{expires_ms, expires_iso, sales_version, seats}` để giữ nguyên mốc `expires_at` ban đầu khi cùng người dùng chọn thêm ghế trong cùng suất (tối đa 20 ghế).
  - Xử lý nguyên tử bằng **Lua script** (`HOLD_SCRIPT`, `RELEASE_SCRIPT`).
  - **Fail-closed (`503`):** Nếu `booking-redis` không sẵn sàng hoặc chưa cấu hình `BOOKING_REDIS_URL`, các endpoint `/seats/hold`, `/bookings` và `/health/ready` trả `503` (consumer `payment_saga` trì hoãn retry).
- **Trạng thái ghế bền vững (`SeatStatus` trong PostgreSQL):**
  - Chỉ còn 8 cột: `id, seat_id, showtime_id, status ('AVAILABLE' | 'BOOKED'), version, sales_version, created_at, updated_at`.
  - Chốt bán dùng **optimistic locking** (`WHERE status = 'AVAILABLE' AND version = :old_version`) kết hợp `UNIQUE (showtime_id, seat_id)`.
- **Khóa tuần tự theo suất chiếu & chống tạo đơn song song:**
  - Dùng `pg_advisory_xact_lock(7810, showtime_id)` thay cho khóa hàng trên `booking_sales_gates`; cờ trạng thái bán `(is_current, is_open, epoch, action)` nằm trực tiếp trên `booking_sales_configurations` kèm `uq_sales_config_current`.
  - Partial unique index `uq_pending_user_show_booking ON bookings (user_id, showtime_id) WHERE booking_status = 'PENDING'` chặn tạo 2 đơn song song cùng user và suất chiếu.

## Luồng giữ ghế và xử lý yêu cầu đồng thời

1. **Giữ ghế (`POST /seats/hold`):**
   - Kiểm tra cấu hình bán đang mở (`is_current AND is_open`), không có đơn `PENDING` chưa hết hạn của cùng user, và ghế chưa `BOOKED` trong PostgreSQL.
   - Chạy Lua script nguyên tử trên `booking-redis`: nếu bất kỳ ghế nào đang bị user khác giữ thì từ chối toàn bộ với `409` (không giữ sót ghế lẻ). Sau Lua script, kiểm tra lại PostgreSQL một lần nữa; nếu có race vừa `BOOKED` hoặc đóng bán, tự nhả các ghế vừa thêm và trả `409`.
   - Khi hết 10 phút, Redis tự động xóa key theo TTL (`PXAT`).
2. **Xem sơ đồ ghế (`GET /seats/showtime/{showtime_id}`):**
   - Hợp nhất `BOOKED` từ PostgreSQL `seat_status` và `HOLD` còn hạn từ Redis `booking-redis` (`MGET`).
3. **Tạo đơn (`POST /bookings`):**
   - Xác minh khóa giữ ghế trên Redis thuộc đúng `user_id`, khớp `sales_version` và tập ghế yêu cầu; giữ nguyên `expires_at` từ Redis.
   - Lưu `Booking` (`PENDING` + `expires_at`), `Ticket` (`PENDING`, đã gộp `BookingDetail` theo `#114`), `BookingFoodItem`, `Checkout` và outbox `CheckoutCreated.v1` trong 1 transaction PostgreSQL.
4. **Xác nhận thanh toán (`PaymentCaptured.v1`):**
   - Lấy advisory lock suất chiếu + khóa hàng `Booking`; xác minh đơn còn `PENDING`, chưa quá `booking.expires_at` (`checkout.deadline`), và khóa giữ trên Redis vẫn thuộc `booking.user_id` với đúng `expires_at`.
   - Chuyển `seat_status` sang `BOOKED` bằng optimistic lock (`version + 1`), phát hành `Ticket` (`ISSUED`), rồi giải phóng key giữ ghế trên Redis trong hook `after_commit` (chỉ xóa khi khớp `expires_ms`, không cướp hold mới nếu đơn đã hết hạn).
5. **Dọn đơn quá hạn (`booking-worker`):**
   - Chỉ quét `bookings` `PENDING` có `expires_at <= now()`, chuyển sang `EXPIRED` + `Ticket` sang `CANCELLED` và phát `BookingExpired.v1`.
