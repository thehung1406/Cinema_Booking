# Cinema Service

> **Ghi chú phiên bản:** Migration `cinema_006` bổ sung danh mục `RoomType` theo #113. Thiết kế mục tiêu #117 chuyển công bố cấu hình bán vé và thao tác quản trị Cinema sang luồng đồng bộ.

Owner PostgreSQL store cho `theaters`, `room_types` (#113), `cinema_rooms`, `seat_types`, `seats`, `showtimes`. API port `8086`. Runtime không có credential DB của Catalog/Booking/Identity/Payment.

- Quản trị `/admin/room-types` cần quyền `rooms.manage`. Khi tạo hoặc sửa phòng, gửi `room_type_id` lấy từ `/admin/catalog`. Snapshot bán vé gửi Booking vẫn dùng mã loại phòng dạng chuỗi.
- Các thao tác thay đổi cấu hình bán vé tiếp tục được `cinema-worker` xử lý qua HTTP với Booking Service, theo quy trình đóng bán, kiểm tra ghế và đơn liên quan rồi công bố phiên bản cấu hình.
- [Sales contract](../../contracts/internal/cinema-sales.v1.md), [runbook lịch sử](../../docs/runbooks/cinema.md), [local evidence M7](../../docs/migration/cinema-phase.md), [ADR 0008 (Superseded)](../../docs/adr/0008-cinema-versioned-sales-gate.md).

Chạy local theo root `compose.yml` và [runbook runtime](../../docs/runbooks/final-runtime.md). Chạy PostgreSQL tests:

```powershell
python scripts/dev/prepare_messaging.py --test
docker compose -p cinema-migration-tests -f infra/compose/compose.migration-tests.yml run --build --rm service-tests
```
