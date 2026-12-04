# Notification Service

Service nghiệp vụ đầu tiên được tách khỏi backend: inbox, delivery job, retry và SMTP có database/credential/process riêng. Không import model nghiệp vụ hoặc truy vấn database monolith.

## Chạy local

Từ root, Python trong lệnh đầu chỉ cần standard library:

```powershell
python scripts/dev/prepare_messaging.py
docker compose --env-file .env.microservices -f compose.yml up -d --build
```

Chuẩn bị [backup/restore](../../docs/runbooks/backup-restore.md) trước khi dùng DB có dữ liệu. Notification có migration riêng `notification_001`, chạy bằng job `notification-migrate` trước consumer/dispatcher.

- Giao diện hiện tại: `http://127.0.0.1:5173`.
- Gateway: `http://127.0.0.1:8080/api/`.
- Notification health: `http://127.0.0.1:8081/health/ready`.
- **Mailpit local:** `http://127.0.0.1:8025`. SMTP mặc định chỉ vào Mailpit, không chuyển thư ra ngoài.

`.env.microservices` và `infra/broker/.runtime/definitions.json` là tệp credential/hash sinh local, bị ignore. Giữ chúng cùng bản backup broker; không xóa rồi sinh credential khác trong khi volume broker vẫn dùng credential cũ. Script không in giá trị bí mật. Notification chỉ nhận cấu hình theo role, không đọc env nguồn.

## Tự động gửi qua Gmail

Sau khi đơn được thanh toán và xác nhận, Booking phát event email chứa địa chỉ người đặt vé và snapshot đơn. Consumer tạo delivery job; dispatcher tự gửi HTML kèm bản văn bản dự phòng. Cần chạy Booking relay, Notification consumer và dispatcher; không cần thao tác gửi trên Gmail.

Adapter hiện tại hỗ trợ SMTP với STARTTLS. Với tài khoản Gmail cho phép mật khẩu ứng dụng:

1. Bật Xác minh 2 bước cho tài khoản gửi.
2. Mở [Mật khẩu ứng dụng Google](https://myaccount.google.com/apppasswords), tạo mật khẩu cho `Cinema Booking`.
3. Tự điền các biến dưới đây vào `.env.microservices` ở root, thay giá trị minh họa bằng Gmail và mật khẩu ứng dụng của bạn. Mật khẩu ứng dụng được nhập liền, không có khoảng trắng; không dùng mật khẩu đăng nhập Google thông thường.

```dotenv
NOTIFICATION_SMTP_HOST=smtp.gmail.com
NOTIFICATION_SMTP_PORT=587
NOTIFICATION_SMTP_TLS=true
NOTIFICATION_SMTP_USER=YOUR_GMAIL_ADDRESS
NOTIFICATION_SMTP_FROM="Cinema Booking <YOUR_GMAIL_ADDRESS>"
NOTIFICATION_SMTP_PASSWORD=YOUR_GOOGLE_APP_PASSWORD
```

Địa chỉ trong `FROM` dùng cùng tài khoản với `USER`. Chỉ lưu credential trong file local đã được ignore; không đưa mật khẩu vào chat, ảnh chụp hoặc git. Không thay thế toàn bộ `.env.microservices` vì file này còn chứa credential của các service khác.

Khi hệ thống đã chạy, tạo lại dispatcher để nhận cấu hình và mẫu email mới (chỉ restart không nạp env mới):

```powershell
docker compose --env-file .env.microservices -f compose.yml up -d --build --no-deps notification-dispatcher
docker compose --env-file .env.microservices -f compose.yml logs --tail 50 notification-dispatcher
```

Lệnh phải chạy cùng Compose project đang vận hành. Nếu hệ thống khởi động với `-p backend`, thêm `-p backend` vào các lệnh Compose trên. Nếu hệ thống chưa chạy, dùng lệnh khởi động đầy đủ ở phần Chạy local trước.

Hoàn tất một đơn mới bằng tài khoản có email bạn kiểm soát rồi kiểm tra hộp thư nhận và Spam. Khi dùng Gmail SMTP, thư không xuất hiện trong Mailpit. Những job PENDING/RETRY đang chờ cũng dùng cấu hình mới, vì vậy cần đối chiếu backlog trước khi chuyển sang Gmail. Đơn đã SENT không tự gửi lại khi thay template hoặc cấu hình.

Các trạng thái chính: `SENT` nghĩa là SMTP đã nhận thư, không bảo đảm thư vào Inbox; `RETRY` sẽ tự thử lại, `DEAD` cần xử lý theo runbook. Máy hoặc worker dừng thì mail chờ xử lý đến khi các process hoạt động lại.

Nếu lỗi `SMTPAuthenticationError`, kiểm tra Gmail, mật khẩu ứng dụng và Xác minh 2 bước; đổi mật khẩu Google có thể thu hồi mật khẩu ứng dụng cũ. Nếu không có mục Mật khẩu ứng dụng, tài khoản có thể bị giới hạn bởi tổ chức, cấu hình khóa bảo mật hoặc Bảo vệ nâng cao. Trường hợp đó cần chính sách phù hợp hoặc tích hợp OAuth riêng; adapter hiện tại chưa hỗ trợ OAuth. Timeout/kết nối lỗi cần kiểm tra mạng ra ngoài tới cổng 587.

Tham khảo chính thức: [Google App Passwords](https://support.google.com/accounts/answer/185833?hl=vi), [SMTP Gmail, cổng 587 và STARTTLS](https://developers.google.com/workspace/gmail/imap/imap-smtp).

## Process và dữ liệu

| Thành phần | Vai trò |
| --- | --- |
| `notification-api` | Health, thống kê trạng thái và retry DEAD job có xác thực/audit |
| `notification-consumer` | RabbitMQ → inbox + delivery job trong cùng transaction → ACK |
| `notification-dispatcher` | Claim/lease job, gửi SMTP ngoài transaction, ghi attempt và trạng thái |
| `notification-db` | Store riêng: delivery_jobs, delivery_attempts và ba bảng messaging kỹ thuật |
| `booking-relay` | Publish event từ outbox của Booking với confirms |
| `rabbitmq` | Public/private vhost, durable queues, DLQ, credential tách theo quyền |

`POST /internal/v1/deliveries/{job_id}/retry` chỉ nhận job DEAD, yêu cầu service credential + bearer user có quyền `notifications.manage`; quyền được hỏi lại ở Identity, không cache. Không gửi lại SENT job bằng endpoint này. Thống kê tại `GET /internal/v1/deliveries/summary` cũng cùng quyền, không trả recipient/payload.

## Chạy test

```powershell
python scripts/dev/prepare_messaging.py --test
docker compose -p cinema-migration-tests -f infra/compose/compose.migration-tests.yml run --build --rm service-tests
```

Môi trường này có PostgreSQL nguồn, PostgreSQL notification, RabbitMQ và Mailpit riêng; không dùng credential/volume ứng dụng. Bao gồm full pipeline chạy consumer/dispatcher thật, giao lại sau mất ACK, duplicate event ID, nhiều consumer/dispatcher, lease recovery, SMTP retry/DEAD/audit và schema migration của service template.

Test runner độc lập chỉ cài package service; mọi lỗi làm runner thất bại. Không chạy ứng dụng monolith.

## Đặc tính và giới hạn

- Callback trùng không tạo thêm event/job; replay event đã nhận không tự gửi lại email.
- SMTP lỗi không rollback payment/booking: việc gửi nằm sau commit và được retry trong store Notification.
- Gửi SMTP theo cơ chế at-least-once. Nếu dispatcher dừng sau khi SMTP nhận thư và trước khi commit `SENT`, lần gửi sau có thể tạo thư trùng. Message-ID cố định theo booking và domain của `NOTIFICATION_SMTP_FROM` để hỗ trợ truy vết.
- Legacy Celery email task còn như bridge cho backlog; ở events mode nó chỉ ghi private outbox, không dùng SMTP. Không bật lại flag legacy khi chưa đối chiếu pending outbox/jobs.
- Broker local một node, chưa phải HA production. Tham số retention, replica/TLS và SMTP thật được cấu hình theo môi trường triển khai.

Xem [runbook](../../docs/runbooks/notification.md), [ADR](../../docs/adr/0003-messaging-and-email-ownership.md) và [kết quả đợt này](../../docs/migration/notification-phase.md).
