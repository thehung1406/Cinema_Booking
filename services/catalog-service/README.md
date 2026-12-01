# Cinema Catalog Service

Owner 7 bảng: `films`, `genres`, `formats`, `film_genres`, `film_formats`, `food_items`, `combo_items`. PostgreSQL/credential, image, Alembic (`catalog_006` bỏ các bảng phụ trợ trước đây) và health riêng; runtime không import ứng dụng cũ hoặc kết nối store miền khác.

Public film/menu/admin giữ contract cũ. Auth quyền hiện hành qua Identity. `POST /internal/v1/food-quotes` là stateless quote: tính toán Decimal giá/thành phần/deadline từ snapshot nhất quán dưới shared advisory lock, còn Booking tự lưu `booking_food_items` và `Checkout.snapshot` nên không sửa đơn cũ khi menu thay đổi. Film ID không hard-delete; trước khi cập nhật hoặc ngừng chiếu phim, Catalog kiểm tra tham chiếu lịch chiếu qua Cinema HTTP (`GET /internal/v1/films/{film_id}/showtimes/references`, fail-closed 503/409). [Contract](../../contracts/internal/catalog.v1.md), [ADR](../../docs/adr/0007-catalog-quotes-and-schedule-references.md).

Chạy local bằng root `compose.yml` theo [runtime cuối](../../docs/runbooks/final-runtime.md). Health: `http://127.0.0.1:8085/health/ready`. Từ thư mục service với `CATALOG_DATABASE_URL`, migration riêng là `alembic upgrade head`. Writer mặc định tắt; dùng one-shot migration profile để copy dữ liệu đã freeze, không nhập/mirror ORM/catalog rows thủ công vào DB legacy.

```powershell
python scripts/dev/prepare_messaging.py --test
docker compose -p cinema-migration-tests -f infra/compose/compose.migration-tests.yml run --build --rm service-tests
```

Tests dùng DB/broker/Redis riêng, gồm real source transfer, kiểm tra tham chiếu lịch chiếu qua Cinema HTTP, stateless quote Decimal/combo changes, gateway aggregation và phim/format/món mới dùng được ở Cinema/Booking mà không mirror về source. [Báo cáo M6](../../docs/migration/catalog-phase.md).

Cập nhật mới: Cinema đã tách store/writer và thay đường schedule legacy bằng sales version/ACK (`POST /internal/v1/films/batch` kết hợp `GET /internal/v1/films/{film_id}/showtimes/references`). Migration `catalog_006` dọn sạch schema Catalog về đúng 7 bảng sở hữu chính. Vận hành mới nhất dùng tám overlay và [báo cáo Cinema](../../docs/migration/cinema-phase.md).
