# Cơ chế chống trùng ghế

> **Ghi chú phiên bản:** Tài liệu này mô tả thiết kế đã chốt theo issue `#115` và `#118` (**Cách 2: Redis giữ ghế tạm + Optimistic Lock trên `SeatStatus`**; code đang được chuyển đổi từ bản `Reservation` + `SalesGate` cũ).

Booking Service tách rõ **giữ ghế tạm thời** (trên Redis `booking-redis`) và **trạng thái sở hữu ghế bền vững** (trên PostgreSQL `seat_status`). Hệ thống xem một ghế là duy nhất trong phạm vi một suất chiếu thông qua ràng buộc `UNIQUE (showtime_id, seat_id)`.

## Kiến trúc dữ liệu chống trùng ghế

- **Giữ ghế tạm thời (10 phút — Redis `booking-redis`):** Lưu trạng thái đang chọn/giữ tạm của người dùng bằng Redis TTL (`BOOKING_HOLD_SECONDS`, mặc định 600 giây) và xử lý nguyên tử bằng **Lua script**. Không lưu `hold_by_user_id`, `hold_expired_at` hay bảng `reservations` trong PostgreSQL.
- **Trạng thái ghế bền vững (`SeatStatus` trong PostgreSQL):** Chỉ còn 2 trạng thái `AVAILABLE | BOOKED`, cột `version: int` dùng cho **optimistic locking**, và ràng buộc `UNIQUE (showtime_id, seat_id)`.

## Luồng giữ ghế và xử lý yêu cầu đồng thời

1. **Giữ ghế (`HOLD` trên Redis):**
   - Booking kiểm tra ghế chưa `BOOKED` trong PostgreSQL và gọi Lua script nguyên tử trên `booking-redis` để kiểm tra toàn bộ danh sách ghế của suất chiếu.
   - Nếu toàn bộ nhóm ghế chưa bị người khác giữ, Redis ghi khóa giữ cho đúng `user_id` kèm TTL 10 phút. Nếu chỉ 1 ghế trong nhóm đang bị giữ hoặc đã `BOOKED`, yêu cầu bị từ chối nguyên tử với HTTP `409` (không giữ sót ghế lẻ).
   - Khi hết 10 phút, Redis tự động hết hạn key (TTL) mà không cần `booking-worker` quét PostgreSQL để dọn `HOLD`.
2. **Tạo đơn (`POST /bookings`):**
   - Kiểm tra khóa giữ ghế trên Redis còn hiệu lực và thuộc đúng người dùng hiện tại, đồng thời kiểm tra lại `SeatStatus` trong PostgreSQL chưa `BOOKED`.
   - Lưu `Booking`, `Ticket` (chứa thông tin ghế và giá vé đã chốt theo `#114`) và `BookingFoodItem` trong PostgreSQL.
3. **Xác nhận thanh toán (`PaymentCaptured.v1`):**
   - Booking xác nhận đơn còn hợp lệ (chưa hết hạn/hủy) và cập nhật các hàng `SeatStatus` từ `AVAILABLE` → `BOOKED` kèm kiểm tra optimistic lock `WHERE status = 'AVAILABLE' AND version = :expected_version` (hoặc chèn mới `BOOKED` dưới ràng buộc `UNIQUE (showtime_id, seat_id)`).
   - Nếu có xung đột ghi đồng thời hoặc ghế đã `BOOKED`, giao dịch bị từ chối nhất quán và không phát hành trùng vé.
   - Khi hủy đơn trước khi xác nhận hoặc quá hạn checkout chưa thanh toán, khóa giữ trên Redis được giải phóng (hoặc tự hết TTL) và `SeatStatus` giữ nguyên `AVAILABLE`.

## Đối chiếu mã nguồn và issue liên quan

- Quy hoạch chuyển đổi sang Redis hold + `SeatStatus` (`AVAILABLE | BOOKED` + `version`): Issue [#115](https://github.com/thehung1406/Cinema_Booking/issues/115) và [#118](https://github.com/thehung1406/Cinema_Booking/issues/118).
- Lịch sử thiết kế cũ (`Reservation` + `SalesGate` trên PostgreSQL): xem [ADR 0009](adr/0009-booking-store-and-immutable-checkout.md) (đã được đánh dấu `Superseded`).
