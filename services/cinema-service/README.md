# Cinema Service

Cinema sở hữu `theaters`, `room_types`, `cinema_rooms`, `seat_types`, `seats` và `showtimes` trong PostgreSQL. API dùng cổng `8086` và kết nối các dịch vụ khác qua HTTP.

- Quản trị `/admin/room-types` cần quyền `rooms.manage`. Khi tạo hoặc sửa phòng, gửi `room_type_id` lấy từ `/admin/catalog`. SalesRead dùng mã loại phòng dạng chuỗi.
- Booking và AI đọc cấu hình qua `GET /internal/v1/sales/{id}` hoặc danh sách có bộ lọc/phân trang. `SalesRead` không có version/epoch/ACK; giá decimal string, digest canonical SHA-256.
- Cinema lấy khóa phòng độc quyền, kiểm tra state Booking/Redis rồi lưu một transaction. `409` giữ nguyên dữ liệu khi có hold/đơn/tham chiếu xung đột; dependency lỗi trả `503` và rollback. Booking giữ ghế xong phải đọc lại cấu hình dưới khóa chia sẻ cùng namespace.
- `cinema_009` bỏ các cột điều khiển bán vé cũ; trạng thái chuyển tiếp chưa hoàn tất thành CLOSED. Quản trị chỉ có Mở/Đóng; `publish` là alias của open. [Cutover #118](../../docs/runbooks/booking-four-tables.md).
- [Sales contract](../../contracts/internal/cinema-sales.v1.md), [runbook lịch sử](../../docs/runbooks/cinema.md), [local evidence M7](../../docs/migration/cinema-phase.md), [ADR 0008 (Superseded)](../../docs/adr/0008-cinema-versioned-sales-gate.md).

Chạy local theo root `compose.yml` và [runbook runtime](../../docs/runbooks/final-runtime.md). Chạy PostgreSQL tests:

```powershell
python scripts/dev/prepare_messaging.py --test
docker compose -p cinema-migration-tests -f infra/compose/compose.migration-tests.yml run --build --rm service-tests
```
