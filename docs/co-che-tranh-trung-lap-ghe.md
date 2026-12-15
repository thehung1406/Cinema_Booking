# Cơ chế chống trùng ghế

> **Ghi chú phiên bản:** Mô tả cơ chế chính thức sau `#114`, `#115` và `#118`: tách giữ ghế tạm thời sang Redis Lua nguyên tử (`booking-redis`) và giữ trạng thái sở hữu bền vững trên PostgreSQL `seat_status` (`AVAILABLE | BOOKED` + `version` optimistic lock). Đã gỡ bỏ hoàn toàn bảng `reservations`, `booking_sales_gates`, trường `reservation_id` và các cột `hold_by_user_id`, `hold_expired_at`.

Booking Service tách rõ **giữ ghế tạm thời** (trên Redis `booking-redis`) và **trạng thái sở hữu ghế bền vững** (trên PostgreSQL `seat_status`). Mỗi ghế là duy nhất trong phạm vi một suất chiếu thông qua ràng buộc `UNIQUE (showtime_id, seat_id)`.

## Kiến trúc dữ liệu chống trùng ghế

- **Giữ ghế tạm thời (10 phút — Redis `booking-redis`):**
  - Key ghế `hold:{showtime_id}:{seat_id}` lưu `{user_id}|{configuration_digest}|{expires_ms}|{expires_iso}` với TTL `BOOKING_HOLD_SECONDS` (mặc định `600` giây, `PXAT`).
  - Key chỉ mục theo user `hold_user:{showtime_id}:{user_id}` lưu `{expires_ms, expires_iso, configuration_digest, seats}` để giữ nguyên mốc `expires_at` ban đầu khi cùng người dùng chọn thêm ghế trong cùng suất (tối đa 20 ghế).
  - Xử lý nguyên tử bằng **Lua script** (`HOLD_SCRIPT`, `RELEASE_SCRIPT`).
  - **Fail-closed (`503`):** Nếu `booking-redis` không sẵn sàng hoặc chưa cấu hình `BOOKING_REDIS_URL`, các endpoint `/seats/hold`, `/bookings` và `/health/ready` trả `503` (consumer `payment_saga` trì hoãn retry).
- **Trạng thái ghế bền vững (`SeatStatus` trong PostgreSQL):**
  - Chỉ còn 7 cột: `id, seat_id, showtime_id, status ('AVAILABLE' | 'BOOKED'), version, created_at, updated_at`.
  - Chốt bán dùng **optimistic locking** (`WHERE status = 'AVAILABLE' AND version = :old_version`) kết hợp `UNIQUE (showtime_id, seat_id)`.
- **Thứ tự khóa & chống tạo đơn song song:**
  - Dùng khóa hàng bi quan (`SELECT ... FOR UPDATE`) theo thứ tự cố định `bookings` (theo `id` tăng) → `seat_status` (theo `seat_id` tăng, một lượt duy nhất qua `lock_seats`) → ghi `tickets`, với `SET LOCAL lock_timeout = '5s'` (`ADR 0014`). Cấu hình bán hiện hành đọc từ Cinema qua HTTP; không giữ khóa ghi Booking khi gọi Cinema.
  - Partial unique index `uq_pending_user_show_booking ON bookings (user_id, showtime_id) WHERE booking_status = 'PENDING'` chặn tạo 2 đơn song song cùng user và suất chiếu.

## Luồng giữ ghế và xử lý yêu cầu đồng thời

1. **Giữ ghế (`POST /seats/hold`):**
   - Kiểm tra cấu hình bán đang mở (`is_open` từ Cinema), không có đơn `PENDING` chưa hết hạn của cùng user, và ghế chưa `BOOKED` trong PostgreSQL.
   - Chạy Lua script nguyên tử trên `booking-redis`: nếu bất kỳ ghế nào đang bị user khác giữ thì từ chối toàn bộ với `409` (không giữ sót ghế lẻ). Sau Lua script, đọc lại Cinema và kiểm tra PostgreSQL; nếu digest đổi, đóng bán, lỗi đọc lại hoặc ghế vừa `BOOKED`, tự nhả các ghế vừa thêm và trả `409`.
   - Khi hết 10 phút, Redis tự động xóa key theo TTL (`PXAT`).
2. **Xem sơ đồ ghế (`GET /seats/showtime/{showtime_id}`):**
   - Hợp nhất `BOOKED` từ PostgreSQL `seat_status` và `HOLD` còn hạn từ Redis `booking-redis` (`MGET`).
3. **Tạo đơn (`POST /bookings`):**
   - Xác minh khóa giữ ghế trên Redis thuộc đúng `user_id`, khớp digest cấu hình và tập ghế yêu cầu; giữ nguyên `expires_at` từ Redis.
   - Lưu `Booking` (`PENDING` + `expires_at`), `Ticket` (`PENDING`, đã gộp `BookingDetail` theo `#114`), `BookingFoodItem`, checkout digest bất biến trên Booking và outbox `CheckoutCreated.v1` trong 1 transaction PostgreSQL.
4. **Xác nhận thanh toán (`PaymentCaptured.v1`):**
   - Claim inbox (`INSERT ... ON CONFLICT DO NOTHING`), khóa hàng `Booking` (`FOR UPDATE`), rồi khóa ghế theo `seat_id`; xác minh đơn còn `PENDING`, chưa quá `booking.expires_at` (`checkout.deadline`), và khóa giữ vẫn thuộc `booking.user_id` với đúng `expires_at`.
   - Chuyển `seat_status` sang `BOOKED` bằng optimistic lock (`version + 1`), phát hành `Ticket` (`ISSUED`), rồi giải phóng key giữ ghế trên Redis trong hook `after_commit` (chỉ xóa khi khớp `expires_ms`, không cướp hold mới nếu đơn đã hết hạn).
5. **Dọn đơn quá hạn (`booking-worker`):**
   - Chỉ quét `bookings` `PENDING` có `expires_at <= now()`, chuyển sang `EXPIRED` + `Ticket` sang `CANCELLED` và phát `BookingExpired.v1`.

Booking chỉ còn bốn bảng nghiệp vụ: bookings, tickets, booking_food_items, seat_status. Xác nhận payment dùng accepted_payment_id và kết quả outbox vĩnh viễn; không đọc Cinema. [Chi tiết cutover](runbooks/booking-four-tables.md).
