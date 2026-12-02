# Booking bốn bảng — cutover #118

Bản này triển khai đồng thời `booking_010`, `cinema_009`, `reporting_084` và code
Booking/Cinema/Payment/Reporting/AI/web tương ứng. Các commit trong nhánh không phải
các đợt phát hành độc lập. Reporting vẫn hoạt động; việc bỏ service thuộc #120.

## Chuẩn bị

- Chạy đầy đủ service-tests với PostgreSQL/Redis/RabbitMQ thật, web test/lint/build và smoke quản trị. Rehearse migration trên bản restore độc lập có dữ liệu lịch sử.
- Backup Booking, Cinema, Payment, Reporting cùng revision/checksum, broker và cấu hình private; xác minh restore. Xác nhận ledger payment cũ đã chuyển sang Payment. `booking_010` từ chối xóa ledger legacy không rỗng chưa bàn giao.
- Cấu hình `BOOKING_CINEMA_ORIGIN=http://cinema-service:8086`; thêm caller `booking` với hash của BOOKING_SERVICE_KEY vào `CINEMA_CALLER_KEY_HASHES`. VNPay merchant/hash/frontend/provider chỉ còn ở Payment.
- Giữ nguyên Compose project/volume. Không chạy initializer, seed hoặc `down -v` trên dữ liệu đã có.

## Cửa sổ dừng ghi

1. Chặn hold/đơn mới và chỉnh sửa Cinema tại ingress; vẫn cho callback và đơn hiện hữu kết thúc. Chờ hold hết hạn hoặc checkout hoàn tất. Drain sự kiện payment và đối soát mọi PAID chưa xác nhận; không ép hết hạn checkout còn hiệu lực.
2. Dừng API/writer Booking và Cinema, expiry worker, payment consumer, relay và report-source liên quan. Đóng băng Payment writer sau khi drain callback. Không để binary cũ ghi schema mới. Giữ backup vừa xác minh.
3. Dùng image mới chạy Alembic Booking → Cinema → Reporting. Ví dụ, trong đúng Compose project hiện hữu:

```powershell
docker compose --env-file .env.microservices -f compose.yml run --rm --no-deps booking-migrate
docker compose --env-file .env.microservices -f compose.yml run --rm --no-deps cinema-migrate
docker compose --env-file .env.microservices -f compose.yml run --rm --no-deps reporting-migrate
```

Migration Booking khóa bảng, kiểm chứng snapshot/checkout/digest/idempotency/receipt
trước khi drop. Dữ liệu mơ hồ làm rollback toàn transaction. Digest cũ được sao
chép nguyên trạng; ghế lấy từ cấu hình lịch sử của đúng đơn. Deadline NULL lịch sử
được chuẩn hóa về deadline checkout đã kiểm chứng (booking_date + 10 phút), rồi
expires_at trở thành NOT NULL; không kéo dài thời gian thanh toán. Receipt chưa có event
được ghi outbox PUBLISHED để phục vụ truy vấn kết quả, không phát lại lịch sử.
Cinema đóng các trạng thái chuyển tiếp chưa hoàn tất. Migration Reporting chuyển
index cấu hình sang nguồn Cinema. Không sửa migration đã phát hành.

4. Đối chiếu schema: chỉ còn `bookings`, `tickets`, `booking_food_items`, `seat_status` là bảng nghiệp vụ Booking, bên cạnh Alembic/messaging/reporting. Không còn trigger/view runtime tham chiếu sáu bảng đã bỏ; mọi trigger phải enabled. So sánh số đơn/vé/đồ ăn, tiền, digest, key/hash, payment được chấp nhận và mã vé với manifest trước migration.
5. Khởi động đồng bộ phiên bản mới, relay/consumer và report-source. Chờ tombstone config Booking cũ và config Cinema mới được nhận; đủ năm watermark Reporting verified, không stale, backlog drain. Không dùng bản consumer Reporting cũ.
6. Smoke bằng tài khoản/dữ liệu kiểm thử đã chuẩn bị: hold → tạo đơn → callback đã ký → nhận vé → lịch sử. Xác minh retry cùng key trả response tạo đơn ban đầu cả sau confirmed/expired; callback lặp/payment thứ hai/đến muộn không cấp thêm vé. Sau đổi giá hoặc tên ghế, checkout/lịch sử đơn cũ giữ nguyên. Dừng Cinema tạm trong rehearsal: lịch sử, checkout cũ và payment vẫn hoạt động. Kiểm tra AI suất/giá/ghế, báo cáo và CSV. Sau đó mở ingress ghi.

## Recovery và lưu trữ

Nếu migration thất bại trước commit, transaction rollback; sửa dữ liệu nguồn trên
bản restore và chạy lại rehearsal. Sau khi đã drop bảng, không downgrade giả lập.
Dừng tất cả writer và phục hồi bộ backup cùng các phiên bản cũ đồng bộ. Với callback
thực trong cửa sổ, phải đối soát provider/event trước khi restore; ưu tiên sửa tiến.

Không xóa hoặc sửa payload PaymentBookingResult.v1 trong outbox, kể cả PUBLISHED:
đây là bằng chứng vĩnh viễn thay receipt. Chỉ một accepted_payment_id trên đơn,
không sửa checkout facts, không xóa vé hoặc giải phóng BOOKED để sửa lỗi bằng tay.
Dùng quy trình đối soát Payment cho tiền đã thu mà không có vé.

Công cụ `booking_service.migrate` là copy offline giữa hai schema bốn bảng.
Với backup cũ, nâng bản backup độc lập qua `booking_010` trước khi copy; công cụ
không còn chuyển trực tiếp nguồn M8 monolith. Cả nguồn/đích phải freeze, không còn
PENDING; checksum toàn cột của bốn bảng và messaging phải khớp. Đích có dữ liệu khác
bị từ chối ghi đè. Giữ sequence high-water, manifest và backup riêng. Payment importer
chỉ dùng adapter đọc nguồn legacy offline trước khi Booking drop bảng payment.

Facade nội bộ `/internal/v1/booking-read/report` đã bỏ vì không còn caller runtime. Dùng `/admin/reports` và CSV của Reporting; capacity lịch sử không lấy từ danh sách suất tương lai. Copy offline giữ sequence high-water của cả nguồn và đích.


### Legacy Payment importer credential

Before running `python -m payment_service.migrate`, supply `PAYMENT_SOURCE_SERVICE_KEY`
from the legacy Booking source's `booking` or `operator` caller. It is used only for
that source's freeze-state read. `PAYMENT_SERVICE_KEY` remains the destination
credential. For a Compose one-off, pass the source credential explicitly with
`run --rm --no-deps -e PAYMENT_SOURCE_SERVICE_KEY payment-migrate python -m payment_service.migrate`.
Never put either key in a manifest or command-line argument. Keep the
source at `booking_009` until transfer/checksum and ownership handoff are complete.

Booking retains a canonical amount/currency fingerprint under the stable payment
ID in `inbox_events` (consumer `booking.capture.v1`), including imported receipts.
Keep these records permanently alongside payment results. This lets Booking reject
contradictory captures even after rejection, while preserving published event
payloads and the internal result endpoint's existing response shape.
