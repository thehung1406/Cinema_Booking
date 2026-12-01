# Cinema Service

> **Ghi chú phiên bản:** Đã cập nhật theo thiết kế mục tiêu **#113** & **#117** (6 thực thể chính gồm `RoomType` độc lập; bỏ `sales_publications`, `cinema_operations`, `cinema-worker`; code đang được triển khai từ bản M10).

Owner PostgreSQL store cho `theaters`, `room_types` (#113), `cinema_rooms`, `seat_types`, `seats`, `showtimes`. API port `8086`. Runtime không có credential DB của Catalog/Booking/Identity/Payment.

- Quản trị `/admin/theaters`, `/admin/room-types` (#113), `/admin/rooms`, `/admin/showtimes`, `/admin/prices` kiểm tra quyền hiện hành từ Identity và xử lý đồng bộ qua HTTP với `booking-service` (chặn xóa/sửa khi đã có vé `BOOKED` hoặc đơn liên quan, cập nhật `Showtime.sales_acknowledged` theo `#117`).
- [Sales contract](../../contracts/internal/cinema-sales.v1.md), [runbook lịch sử](../../docs/runbooks/cinema.md), [local evidence M7](../../docs/migration/cinema-phase.md), [ADR 0008 (Superseded)](../../docs/adr/0008-cinema-versioned-sales-gate.md).

Chạy local theo root `compose.yml` và [runbook runtime](../../docs/runbooks/final-runtime.md). Chạy PostgreSQL tests:

```powershell
python scripts/dev/prepare_messaging.py --test
docker compose -p cinema-migration-tests -f infra/compose/compose.migration-tests.yml run --build --rm service-tests
```
