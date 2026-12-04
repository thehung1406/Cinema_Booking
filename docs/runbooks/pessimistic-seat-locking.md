# Cutover pessimistic seat holds

Không chạy code Redis cũ trên schema mới; không xóa volume hoặc dùng down -v.
Rehearse trên bản restore độc lập trước khi đổi database đang phục vụ.

1. Chặn hold/checkout mới và sửa Cinema tại ingress. Vẫn nhận callbacks/hoàn tất
   đơn cũ. Chờ mọi Redis hold hết hiệu lực, hết PENDING, drain events và đối soát
   PAID chưa có kết quả; không ép hết hạn checkout còn hiệu lực.
2. Dừng Booking writers/worker/consumer và Cinema writers; đặt cả hai
   WRITES_ENABLED=false. Backup database, revision/checksum và trạng thái payment.
   Giữ Redis cũ dừng để phục hồi.
3. Image mới chạy Booking Alembic tới booking_012. Migration từ chối PENDING chưa
   drain và không HTTP/seed. Khởi động API mới frozen để phục vụ inventory reads.
4. Cung cấp OPERATOR_SERVICE_KEY qua environment/secret (caller operator của Cinema),
   không đưa key vào command line. Chạy các lệnh sau với đúng Compose project:

```powershell
docker compose --env-file .env.microservices -f compose.yml run --rm --no-deps -e OPERATOR_SERVICE_KEY booking-migrate python -m booking_service.seat_inventory --dry-run
docker compose --env-file .env.microservices -f compose.yml run --rm --no-deps -e OPERATOR_SERVICE_KEY booking-migrate python -m booking_service.seat_inventory --apply --frozen
docker compose --env-file .env.microservices -f compose.yml run --rm --no-deps -e OPERATOR_SERVICE_KEY booking-migrate python -m booking_service.seat_inventory --dry-run
```

5. CLI xác minh writes_enabled của cả API Cinema và API Booking đang chạy, ngoài
   flag/config của process CLI. BOOKING_BOOKING_ORIGIN mặc định là
   http://booking-service:8087. Export Cinema có total_showtimes và SHA-256 tập ID
   độc lập với trang dữ liệu; thiếu suất hoặc đổi manifest giữa các trang bị từ chối.
   Lưu manifest showtimes/expected_seats/missing_seats/booked_preserved. Dry-run
   cuối phải missing_seats=0; đối chiếu BOOKED, đơn/vé/đồ ăn/digest/outbox với backup.
   CLI bao gồm CLOSED/past. BOOKED lệch cấu hình phải điều tra, không tự xóa.
6. Phát hành đồng bộ web/AI có token; bật worker/consumer/relay và writes. Smoke
   create-show→inventory→hold→checkout→payment→vé; hủy nhả ngay; hold chưa checkout
   hết hạn được nhả; callback lặp/muộn không lấy ghế mới. Booking không cần Redis.
7. SEAT_INVENTORY_NOT_READY nghĩa là suất/cấu hình có thể đã lưu CLOSED: reload,
   Đồng bộ ghế qua POST /admin/showtimes/{id}/seat-inventory/sync rồi mở bán nếu
   hợp lệ. Repair từng affected_showtime_id; sync-only không mở suất past/CLOSED/0
   ghế. Không POST tạo suất lại. SEAT_LOCK_BUSY giữ nguyên body/key khi retry.

Rollback sau schema change cần dừng writer và restore backup đồng bộ; đối soát
callbacks đã thu tiền trước restore, ưu tiên repair forward. Không downgrade giả.
