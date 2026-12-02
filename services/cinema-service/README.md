# Cinema Service

Cinema sở hữu `theaters`, `room_types`, `cinema_rooms`, `seat_types`, `seats` và `showtimes` trong PostgreSQL. API dùng cổng `8086` và kết nối các dịch vụ khác qua HTTP.

- Quản trị `/admin/room-types` cần quyền `rooms.manage`. Khi tạo hoặc sửa phòng, gửi `room_type_id` lấy từ `/admin/catalog`. Snapshot bán vé gửi Booking vẫn dùng mã loại phòng dạng chuỗi.
- Thao tác đổi cấu hình bán vé chạy đồng bộ trong API. Cinema khóa phòng, yêu cầu Booking đóng bán, kiểm tra lượt giữ ghế và đơn liên quan, rồi lưu và công bố phiên bản mới. API trả `200` khi hoàn thành, `409` khi có xung đột hoặc `503` khi chưa xác nhận được phản hồi của dịch vụ phụ thuộc.
- Migration `cinema_008` chuyển xác nhận của phiên bản hiện tại sang `showtimes.sales_acknowledged` rồi xóa `sales_publications`, `cinema_operations` và `cinema_rooms.operation_id`. Nếu lỗi đồng bộ xảy ra sau khi Cinema đã lưu, chọn **Công bố lại** trong trang lịch chiếu hoặc gọi `POST /admin/showtimes/{id}/sales/publish` sau khi Booking phục hồi.
- [Sales contract](../../contracts/internal/cinema-sales.v1.md), [runbook lịch sử](../../docs/runbooks/cinema.md), [local evidence M7](../../docs/migration/cinema-phase.md), [ADR 0008 (Superseded)](../../docs/adr/0008-cinema-versioned-sales-gate.md).

Chạy local theo root `compose.yml` và [runbook runtime](../../docs/runbooks/final-runtime.md). Chạy PostgreSQL tests:

```powershell
python scripts/dev/prepare_messaging.py --test
docker compose -p cinema-migration-tests -f infra/compose/compose.migration-tests.yml run --build --rm service-tests
```
