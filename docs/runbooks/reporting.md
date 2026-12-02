# Reporting — tổng hợp đồng bộ tại Gateway

Đường chạy chuẩn: [runtime cuối](final-runtime.md), [Gateway README](../../gateway/README.md), [ADR 0011 (superseded)](../adr/0011-reporting-owned-projection.md).

## Luồng tổng hợp (`/admin/reports`, `/admin/reports.csv`)

1. Gateway (`gateway/app/aggregation.py`) xác thực bearer token và quyền `reports.view` qua `POST /internal/v1/auth/introspect` trên Identity bằng `GATEWAY_SERVICE_KEY`.
2. Gateway gọi song song bằng `asyncio.gather`:
   - `GET /internal/v1/reports/summary` trên `booking-service`: doanh thu (vé + đồ ăn của đơn `CONFIRMED` + `PAID` + `accepted_payment_id IS NOT NULL` + `currency='VND'`), số đơn, số vé hợp lệ (`ISSUED`/`USED`), ghế `BOOKED` theo `showtime_id` và `fallback_title` từ `catalog_film_snapshot`.
   - `GET /internal/v1/reports/summary` trên `cinema-service`: `seat_slots` mở bán (tính các suất không `CANCELLED` thuộc phòng `ACTIVE` và rạp chưa xóa trong khoảng ngày) cùng `room_active_seats` và `film_ids`.
   - `POST /internal/v1/report-sentiments` trên `review-service`: thống kê cảm xúc đã duyệt theo ngày Việt Nam (`Asia/Ho_Chi_Minh`) và đúng `content_version`; khi lọc `theater_id`, chỉ lấy theo `film_ids` mà Cinema trả về (trả toàn `0` nếu rạp không có suất).
   - `POST /internal/v1/films/batch` (`include_retired=true`) trên `catalog-service` theo từng lô tối đa 200 phim để lấy tên phim hiện hành.
3. Xuất CSV dùng UTF-8 BOM (`\ufeff`), header `film_id,title,revenue_vnd,bookings,tickets,as_of,stale`, thoát công thức Excel (`'` trước `= + - @ \t \r \n`).

## Chẩn đoán

- **401 / 403:** Thiếu bearer token hoặc tài khoản chưa được cấp quyền `reports.view` trong Identity.
- **422:** Khoảng lọc không hợp lệ (`end_date < start_date` hoặc vượt quá 367 ngày).
- **503:** `identity-service`, `booking-service`, `cinema-service` hoặc `review-service` tạm thời không khả dụng hoặc chưa cấu hình `GATEWAY_SERVICE_KEY` hợp lệ.
- **`stale: true`:** Xảy ra khi `catalog-service` lỗi hoặc thiếu tên phim cho một mã phim; báo cáo vẫn trả đầy đủ doanh thu/vé và dùng `fallback_title` từ đơn hoặc `Phim #<film_id>`.

## Dọn broker từ bản trước `#120`

Trên môi trường từng chạy `reporting-service`, sau khi nâng cấp `definitions.json` từ `python scripts/dev/prepare_messaging.py`, operator xóa hai queue cũ `reporting.bootstrap.v1` và `reporting.dead.v1` trên vhost `/cinema-public` nếu không còn nhu cầu lưu trữ.
