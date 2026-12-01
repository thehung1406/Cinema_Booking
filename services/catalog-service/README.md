# Cinema Catalog Service

> **Ghi chú phiên bản:** Đã cập nhật theo thiết kế mục tiêu **#116** (7 thực thể chính; bỏ `schedule_bindings`, `schedule_binding_closures`, `food_quotes`; code đang được triển khai từ bản M10).

Owner `films`, `genres`, `formats`, `film_genres`, `film_formats`, `food_items`, `combo_items`. PostgreSQL/credential, image, Alembic và health riêng; runtime không import ứng dụng cũ hoặc kết nối store miền khác.

- Public film/menu/admin giữ contract hiện hành; phân quyền kiểm tra qua Identity.
- `cinema-service` kiểm tra phim/định dạng/ngày phát hành trực tiếp qua private HTTP API thay cho bảng `schedule_bindings` (#116).
- `booking-service` lấy giá và thành phần món ăn trực tiếp qua private HTTP API và chụp snapshot vào `booking_food_items` thay cho `food_quotes` (#116).

[Contract](../../contracts/internal/catalog.v1.md), [ADR 0007 (Superseded)](../../docs/adr/0007-catalog-quotes-and-schedule-references.md), [Báo cáo M6 (lịch sử)](../../docs/migration/catalog-phase.md).

Chạy local bằng root `compose.yml` theo [runtime cuối](../../docs/runbooks/final-runtime.md). Kiểm tra bằng test container:

```powershell
python scripts/dev/prepare_messaging.py --test
docker compose -p cinema-migration-tests -f infra/compose/compose.migration-tests.yml run --build --rm service-tests
```
