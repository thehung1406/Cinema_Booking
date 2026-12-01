# Cinema Catalog Service

Owner 7 bảng sạch: `films`, `genres`, `formats`, `film_genres`, `film_formats`, `food_items`, `combo_items` (migration `catalog_006` đã gỡ `schedule_bindings`, `schedule_binding_closures`, `food_quotes`). PostgreSQL/credential, image, Alembic và health riêng; runtime không import ứng dụng cũ hoặc kết nối store miền khác.

- Public film/menu/admin giữ contract hiện hành; phân quyền kiểm tra qua Identity.
- `cinema-service` kiểm tra phim/định dạng/ngày phát hành trực tiếp qua `POST /internal/v1/films/batch`; ngược lại Catalog kiểm tra tham chiếu lịch chiếu qua Cinema HTTP (`GET /internal/v1/films/{film_id}/showtimes/references`, fail-closed 503/409) thay cho bảng `schedule_bindings` (#116).
- `booking-service` gọi `POST /internal/v1/food-quotes` stateless (tính toán Decimal giá/thành phần/deadline dưới shared advisory lock, không ghi bảng `food_quotes`) và chụp snapshot bất biến vào `booking_food_items` và `Checkout.snapshot` (#116).

[Contract](../../contracts/internal/catalog.v1.md), [ADR 0007 (Superseded)](../../docs/adr/0007-catalog-quotes-and-schedule-references.md), [Báo cáo M6 (lịch sử)](../../docs/migration/catalog-phase.md).

Chạy local bằng root `compose.yml` theo [runtime cuối](../../docs/runbooks/final-runtime.md). Health: `http://127.0.0.1:8085/health/ready`. Kiểm tra bằng test container:

```powershell
python scripts/dev/prepare_messaging.py --test
docker compose -p cinema-migration-tests -f infra/compose/compose.migration-tests.yml run --build --rm service-tests
```

Tests dùng DB/broker/Redis riêng, gồm real source transfer, kiểm tra tham chiếu lịch chiếu qua Cinema HTTP, stateless quote Decimal/combo changes, gateway aggregation và phim/format/món mới dùng được ở Cinema/Booking mà không mirror về source.
