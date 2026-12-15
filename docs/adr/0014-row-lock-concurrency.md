# ADR 0014 — Bỏ advisory lock, chuyển sang khóa hàng bi quan theo thứ tự cố định và ràng buộc duy nhất

- **Trạng thái:** Accepted (thay thế một phần [ADR 0013](0013-pessimistic-seat-locking.md))
- **Ngày:** 2026-12-15

## Bối cảnh

`booking-service`, `payment-service` và gói dùng chung `cinema_platform.consume.once` trước đây dùng 5 `pg_advisory_xact_lock` làm mutex ở tầng ứng dụng để tuần tự hóa tranh chấp đồng thời, kèm 3 hàm trigger trong migration `booking_010` (`booking_checkout_guard`, `cinema_validate_booking_seat`, `cinema_validate_ticket`) cũng gọi `pg_advisory_xact_lock(7810, showtime_id)`.

Khóa tư vấn (advisory lock) theo suất chiếu có hai hạn chế:
1. Tuần tự hóa toàn bộ thao tác ghi trên cùng một suất chiếu dù người dùng thao tác trên các ghế khác nhau.
2. Là mutex ẩn ở tầng câu lệnh, không hiện diện trực tiếp trong schema (ràng buộc / chỉ mục duy nhất), đồng thời dễ phát sinh đảo ngược thứ tự khóa với row lock khi trigger cũng gọi `pg_advisory_xact_lock`.

Ngoài phạm vi quyết định này (giữ nguyên): advisory lock ở các script di trú `migrate.py`, `catalog-service` (menu), `cinema-service` (`7811` / room type), `identity-service` (bootstrap) và `ai-service` (documents).

## Quyết định

Thay thế toàn bộ 5 advisory lock runtime và 3 lời gọi advisory trong trigger bằng **khóa hàng bi quan (`SELECT ... FOR UPDATE`) theo một thứ tự khóa cố định** kết hợp **ràng buộc duy nhất của PostgreSQL** và **claim inbox nguyên tử**:

### 1. Quy tắc thứ tự khóa cố định (`booking-service`)

Mọi luồng ghi trên `booking-service` phải tuân thủ đúng một thứ tự khóa duy nhất:

`bookings` (`FOR UPDATE`, theo `id` tăng) → `seat_status` (`FOR UPDATE`, theo `seat_id` tăng, **một lượt duy nhất** qua `lock_seats`) → ghi `tickets`.

- Không luồng nào được khóa hàng `bookings` (`FOR UPDATE`) sau khi đã giữ khóa trên `seat_status`. Khi cần kiểm tra lại đơn `PENDING` sau khi đã khóa ghế (như trong `release()`), dùng `SELECT` thường (READ COMMITTED luôn thấy bản ghi mới nhất đã commit).
- Thay `lock_showtime(db, showtime_id)` bằng `set_lock_timeout(db)` (`SET LOCAL lock_timeout = '5s'`).
- Endpoint đọc thống kê `GET /internal/v1/sales/{showtime_id}/state` dùng `SELECT id FROM seat_status WHERE showtime_id = :id ORDER BY seat_id FOR SHARE` để chờ các giao dịch ghi ghế đang dở.
- `hold()`, `release()` và `_complete_checkout()` chạy `expire_show()` và commit riêng trước khi mở giao dịch chính để không giữ khóa lẫn giữa ghế hết hạn và ghế yêu cầu.

### 2. Ánh xạ thay thế 5 advisory lock và 3 trigger

| Vị trí cũ | Advisory cũ | Cơ chế thay thế |
|---|---|---|
| `cinema_platform/consume.py:once()` | `pg_advisory_xact_lock(hashtextextended(key, 9))` | Claim trước bằng `INSERT INTO inbox_events ... ON CONFLICT DO NOTHING RETURNING event_id`; nếu trùng thì `db.get` so checksum (`ValueError` nếu lệch payload). |
| `booking_service/bookings.py` (Idempotency-Key) | `pg_advisory_xact_lock(hashtextextended(key, 2))` | Bắt `IntegrityError` trên `uq_booking_user_idempotency` và `uq_pending_user_show_booking`, `rollback()` rồi gọi `_replay()` để trả kết quả của yêu cầu đầu hoặc `409`. |
| `booking_service/sales.py:lock_showtime` | `pg_advisory_xact_lock(7810, showtime_id)` | Thứ tự khóa `bookings` → `seat_status` (`ORDER BY seat_id FOR UPDATE`) + partial unique index `uq_pending_user_show_booking` (đã có từ migration `008`) + kiểm tra lại dưới khóa ở `release()` và `finalize_hold()` (`all(hold_token)` và `len(group) <= 20`). |
| `booking_service/payment_saga.py` | `pg_advisory_xact_lock(hashtextextended(key, 8))` | Dựa vào `once()`, `FOR UPDATE` trên `bookings`, `uq_booking_accepted_payment_id` và PK của `inbox_events` (`booking.capture.v1`). |
| `payment_service/service.py:lock` | `pg_advisory_xact_lock(8812, booking_id)` | `lock_booking_payments(db, booking_id)` khóa mọi dòng `payments` của đơn theo `ORDER BY id FOR UPDATE` (`populate_existing=True`) để tuần tự hóa IPN/Return và bảo vệ kiểm tra `DUPLICATE_PAYMENT`; thêm partial unique index `uq_payment_pending_checkout` (migration `payment_008`) và bắt `IntegrityError` trong `attempt()`. |
| Trigger `booking_checkout_guard`, `cinema_validate_booking_seat`, `cinema_validate_ticket` | `PERFORM pg_advisory_xact_lock(7810, ...)` | Migration `booking_013` bỏ advisory trong 3 hàm trigger; `cinema_validate_ticket` khóa dòng `seat_status` (`WHERE showtime_id = s_id AND seat_id = NEW.seat_id AND status = 'BOOKED' FOR UPDATE`) trước khi kiểm tra vé đang hoạt động. |

### 3. Migration liên quan

- `services/booking-service/alembic/versions/013_row_lock_concurrency.py` (`booking_013`): viết lại 3 hàm trigger (hỗ trợ `downgrade()` về bản `010`).
- `services/payment-service/alembic/versions/008_pending_checkout_unique.py` (`payment_008`): kiểm tra trùng và tạo `CREATE UNIQUE INDEX uq_payment_pending_checkout ON payments(booking_id, checkout_version) WHERE status = 'PENDING'` (hỗ trợ `downgrade()`).

## Hệ quả

- **Tích cực:** Các thao tác giữ ghế/checkout trên các ghế khác nhau trong cùng một suất có thể chạy song song thay vì bị chặn chung ở một khóa suất chiếu. Mọi ràng buộc bất biến hiển hiện trực tiếp trong schema và dễ kiểm chứng bằng kiểm thử đồng thời.
- **Xử lý tranh chấp:** Lỗi PostgreSQL `55P03` (lock timeout) và `40P01` (deadlock) ở API Booking tiếp tục ánh xạ sang HTTP `409` với mã `SEAT_LOCK_BUSY`; consumer RabbitMQ tự rollback và retry theo `_TRANSIENT_SQLSTATES`.
- **Rủi ro còn lại được chấp nhận:** Nếu cùng một người dùng gửi lệnh `hold` mới cho ghế khác đúng vào khoảng cửa sổ giữa lúc `checkout` chưa commit, có thể còn lại một ghế `HOLD` thừa của chính người dùng đó (nằm ngoài đơn `PENDING`). Ghế này tự được `expire_show` thu hồi khi hết hạn và không gây bán trùng.
