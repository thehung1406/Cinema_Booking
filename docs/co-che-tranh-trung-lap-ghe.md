# Cơ chế chống trùng ghế

Booking Service quản lý lượt giữ ghế, đơn đặt vé và trạng thái ghế trong PostgreSQL của dịch vụ. Hệ thống xem một ghế là duy nhất trong phạm vi một suất chiếu, với ràng buộc `UNIQUE (showtime_id, seat_id)`. Cơ chế hiện hành bắt đầu từ [ADR 0009](adr/0009-booking-store-and-immutable-checkout.md). Redis và Celery thuộc thiết kế monolith trước đây.

## Giữ ghế và xử lý yêu cầu đồng thời

Khi nhận yêu cầu giữ một nhóm ghế, Booking lấy khóa hàng `SELECT … FOR UPDATE` trong transaction PostgreSQL theo thứ tự sau.

1. Khóa `SalesGate` của suất chiếu để tuần tự hóa các thao tác ghi trên cùng suất. Kiểm tra cổng đang mở bán, xử lý các lượt giữ đã hết hạn và kiểm tra ghế theo phiên bản bán vé hiện hành.
2. Khóa `Reservation` hiện có của người dùng cho suất đó, nếu có. Khi một luồng xử lý cả reservation và đơn đã tạo, nó khóa `Reservation` rồi `Booking` trước khi khóa ghế.
3. Khóa các hàng `SeatStatus` đã tồn tại theo thứ tự `seat_id` tăng dần. Nếu một ghế đã bán hoặc đang được reservation khác giữ còn hạn, từ chối cả nhóm với HTTP `409`. Nếu hợp lệ, tạo các hàng ghế còn thiếu và ghi toàn bộ nhóm ở trạng thái `HOLD` trong cùng transaction.

Ví dụ, hai người cùng yêu cầu giữ A1 và A2 dù gửi danh sách theo thứ tự khác nhau. Yêu cầu lấy được khóa suất trước ghi và commit cả hai ghế. Yêu cầu còn lại đọc trạng thái sau khi lấy được khóa, thấy ghế đã được giữ và nhận `409`. Khi hai nhóm chỉ trùng một phần, yêu cầu bị từ chối cũng không giữ riêng các ghế còn trống trong nhóm.

Đối chiếu thứ tự khóa và tính duy nhất với [khóa suất chiếu](../services/booking-service/src/booking_service/sales.py), [giữ và khóa ghế](../services/booking-service/src/booking_service/reservations.py), [thứ tự khóa khi xử lý đơn](../services/booking-service/src/booking_service/booking_repo.py) và [ràng buộc PostgreSQL](../services/booking-service/alembic/versions/001_booking_store.py).

## Thời hạn giữ và checkout

Mỗi người dùng có tối đa một reservation ở trạng thái `ACTIVE` hoặc `CHECKOUT` cho một suất chiếu. Khi tạo reservation, Booking ghi `expires_at` dựa trên `BOOKING_HOLD_SECONDS`, mặc định 600 giây. Thêm ghế hoặc gửi lại yêu cầu dùng cùng mốc hết hạn.

Checkout kiểm tra danh sách ghế khớp với reservation và từng ghế vẫn thuộc đúng reservation, còn hạn và đúng phiên bản bán vé. Checkout chốt danh sách ghế, giữ nguyên hạn và chuyển reservation sang `CHECKOUT`. Mỗi reservation chỉ tạo được một đơn.

Khi nhận sự kiện thanh toán, Booking kiểm tra đơn, checkout và quyền giữ ghế dưới khóa trước khi chuyển ghế sang `BOOKED` và cấp vé. Nếu thanh toán đến sau hạn, Booking từ chối xác nhận lượt giữ cũ và không ghi đè lượt giữ của người đến sau.

Đối chiếu với [cấu hình thời hạn](../services/booking-service/src/booking_service/config.py), [tạo checkout](../services/booking-service/src/booking_service/bookings.py), [xác nhận thanh toán](../services/booking-service/src/booking_service/payment_saga.py) và [ADR 0010 về ranh giới Booking và Payment Service](adr/0010-payment-saga.md).

## Hết hạn và giải phóng ghế

- Khi đọc sơ đồ, Booking chỉ hiển thị `HOLD` nếu lượt giữ còn hạn. Ghế đã hết hạn hiển thị `AVAILABLE` nếu suất và ghế còn mở bán, hoặc `UNAVAILABLE` nếu điều kiện bán không còn thỏa. Thao tác đọc không sửa dữ liệu.
- Khi được bật ghi, `booking-worker` tìm các suất có reservation `ACTIVE` hoặc `CHECKOUT` đã đến hạn và gọi `expire_show()` trong một transaction cho từng suất. Hàm dùng cùng thứ tự khóa, chuyển reservation sang `EXPIRED` và chỉ đưa về `AVAILABLE` những ghế còn ở trạng thái `HOLD` và mang đúng ID reservation đang hết hạn. Đơn `PENDING` đi kèm chuyển sang `EXPIRED` và phát `BookingExpired.v1` trong cùng transaction.
- Worker nghỉ một giây sau mỗi vòng. Việc dọn dữ liệu còn phụ thuộc thời gian xử lý và chờ khóa. Luồng giữ ghế cũng gọi `expire_show()` trước khi xét yêu cầu mới.

Đối chiếu với [đọc sơ đồ và giải phóng ghế](../services/booking-service/src/booking_service/reservations.py), [vòng lặp worker](../services/booking-service/src/booking_service/worker.py) và [cấu hình triển khai](../compose.yml).

## Kiểm chứng trong mã nguồn

- [Test PostgreSQL của Booking](../services/booking-service/tests/test_booking.py) kiểm tra hai yêu cầu giữ ghế đồng thời, từ chối cả nhóm khi một ghế xung đột, một đơn mỗi reservation và hạn checkout cố định.
- [Test tích hợp Booking và Payment](../services/payment-service/tests/test_saga.py) kiểm tra thanh toán đến muộn với một lượt giữ mới trên cùng nhóm ghế.
