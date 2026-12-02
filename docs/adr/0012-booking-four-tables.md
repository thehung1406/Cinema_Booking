# ADR 0012 — Booking bốn bảng và Cinema live reads

Ngày: 02/12/2026. Phạm vi: #118; triển khai cần cửa sổ dừng ghi theo runbook.

Booking giữ bookings, tickets, booking_food_items và seat_status. Đơn lưu các facts
phim/rạp/phòng/ngày/giờ, checkout digest, key/hash idempotency và payment được chấp
nhận; vé giữ tên/loại ghế/giá lịch sử. Trigger cấm sửa facts, xóa vé, giải phóng ghế
BOOKED hoặc đổi accepted payment. Kết quả payment nằm trong outbox vĩnh viễn với
ID xác định, thay bảng receipt; migration không phát lại sự kiện lịch sử.

Cinema cung cấp SalesRead qua HTTP dưới khóa phòng chia sẻ. Booking giữ ghế bằng
Lua rồi đọc lại cấu hình và ghế BOOKED; lỗi/đổi cấu hình bù trừ đúng owner/deadline.
Cinema sửa cấu hình dưới khóa phòng độc quyền và kiểm tra state Booking/Redis;
không còn close/import/open, sales_version, epoch hoặc ACK. Checkout, lịch sử và
xác nhận payment dùng facts đã lưu, hoạt động khi Cinema gián đoạn.

Reporting lấy capacity từ Cinema, lọc doanh thu theo Booking lịch sử và đối chiếu
Payment đã trả đúng amount/version. AI lấy suất/giá Cinema, availability Booking.
Không thêm bảng phụ, dependency hay cơ chế ghi song song. Đổi lại, cần triển khai
đồng bộ và rollback sau drop bằng backup, không downgrade tái tạo dữ liệu giả.

[Hợp đồng](../../contracts/internal/cinema-sales.v1.md) · [Runbook](../runbooks/booking-four-tables.md)
