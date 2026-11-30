# Reporting — backfill, freshness và phục hồi

Đường chạy chuẩn: [runtime cuối](final-runtime.md), [contract](../../contracts/internal/reporting.v1.md), [ADR](../adr/0011-reporting-owned-projection.md). Root runtime chỉ Reporting DB được truy cập bởi Reporting; capture của mỗi owner truy cập own DB của owner đó.

## Chẩn đoán

API `/admin/reports` yêu cầu `reports.view`; CSV dùng cùng bộ lọc/quyền. Kiểm tra `stale`, `as_of`, `watermarks` từng nguồn. Một thay đổi entity làm nguồn mất verified cho đến khi count và digest projection khớp nguồn. Khi dữ liệu ổn định, heartbeat mỗi 10 giây cập nhật watermark xác minh bằng digest đã lưu. Quá 60 giây mặc định báo stale. Nguồn rỗng phát checkpoint ban đầu với count 0. Nếu Identity lỗi, protected report fail closed; nếu broker lỗi, projection cũ vẫn đọc được kèm stale.

Doanh thu theo phim gồm vé và đồ ăn của các đơn hợp lệ. Nếu projection Catalog thiếu tên phim, báo cáo lấy tên snapshot của đơn hợp lệ có ID lớn nhất trong các đơn có tên, hoặc hiển thị `Phim #<id>`. JSON và CSV vẫn trả tổng doanh thu kèm `stale=true`, kể cả khi đủ watermark đã xác minh.

Kiểm tra health 5 source APIs, 5 `*-report-source`, `reporting-worker`, RabbitMQ và DLQ. Endpoint nội bộ `/internal/v1/reporting/state` cần service key, trả generation/pending; không ghi key/DSN vào log. Dirty revision và outbox tồn tại bền vững qua restart; không reset bảng/checkpoint để làm dashboard xanh.

Source trigger ghi dirty trong business transaction. Materializer khóa từng dirty key, đọc export view, tạo full replacement hoặc tombstone và outbox cùng transaction. Intermediate versions có thể coalesce; consumer không cộng delta nên replay không nhân doanh thu. Capture tạo full checkpoint sau khởi tạo hoặc khi có fact mới, khi đã xử lý hết dirty key và publish xong fact đang chờ. Heartbeat gửi trực tiếp qua RabbitMQ và dùng lại count/digest của checkpoint gần nhất. Consumer giữ cache digest projection qua các heartbeat và tính lại sau khi projection thay đổi. Watermark dùng thời điểm kiểm tra ở nguồn để delivery đến muộn giữ đúng tuổi.

## Backfill/repair snapshot

1. Freeze Reporting consumer (`reporting-worker`), đặt `REPORTING_WRITES_ENABLED=false`; giữ durable queue. Đối với generation không đổi có thể để owner/capture chạy, snapshot và events chồng nhau an toàn. Với restore ngược lịch sử phải freeze cả source writer/capture trước.
2. Backup Reporting và source liên quan, ghi generation/revision/checkpoint/count, xác nhận intended repair. Dừng các job có khả năng tự restart source writer nếu đang restore.
3. Chạy bootstrap CLI theo runtime runbook, `--source booking` (hoặc source cần sửa) / mặc định tất cả. Manifest phân trang bất biến trong thời gian lưu và có checksum đầy đủ. Nếu đọc trang gặp 404 do snapshot đã hết hạn, chạy lại bootstrap để lấy manifest mới. Bootstrap giữ revision mới hơn đã nhận; không dùng nó để ép dữ liệu cũ đè dữ liệu mới. Không chỉnh một fact cùng version sang payload khác.
4. Đối chiếu business totals với owner. Bật writer/worker; đợi tín hiệu khớp digest từ đủ năm nguồn rồi mới xác nhận fresh. Theo dõi DLQ/backlog đến drain.

Source generation mismatch bị từ chối có chủ đích. Khi DB nguồn được dựng lại/restore không tương thích, chọn paired backups tương thích hoặc dựng Reporting DB/projection mới có generation được xác nhận và full snapshot/stream của tất cả nguồn. Chặn traffic báo cáo trong lúc hoán đổi DB. Retain DB cũ và audit mọi thao tác; không đổi generation trong một hàng để bỏ qua guard, giữ nguyên queue và dùng chính sách retention bên dưới cho inbox Reporting.

## Cập nhật binding trên broker đang chạy

Chỉ operator được ủy quyền thực hiện trên broker đích đã xác nhận. Dùng kênh quản trị riêng trong mạng broker. Giữ thông tin xác thực ngoài lệnh, log và cấu hình của service. Broker mới tự nhập đủ binding từ definitions khi khởi tạo.

1. Chạy `python scripts/dev/prepare_messaging.py` và xác nhận file definitions đã cập nhật trong container. Nhập `/etc/rabbitmq/definitions.json` bằng `rabbitmqctl import_definitions` trên broker đích. Import bổ sung binding và quyền publish heartbeat cho năm tài khoản reporting-publisher. Binding dư được rà soát ở bước 3.
2. Dùng `GET /api/bindings/%2Fcinema-public/e/cinema.events.v1/q/reporting.bootstrap.v1` để xác nhận đủ 18 binding. Các khóa `ReportFactChanged.v1.reporting-source:<owner>`, `ReportCheckpoint.v1.reporting-source:<owner>` và `ReportHeartbeat.v1.reporting-source:<owner>` có đúng một binding cho mỗi owner `booking`, `payment`, `catalog`, `cinema`, `review`. Dùng `rabbitmqctl list_topic_permissions -p /cinema-public` để kiểm tra mỗi tài khoản `reporting-publisher-<owner>` chỉ có quyền gửi heartbeat của chính owner đó. Ba khóa còn lại là `BookingConfirmed.v1`, `ReviewChanged.v1` và `ReviewSentimentUpdated.v1`. Xác nhận `PaymentCaptured.v1` vẫn đến `booking.payment.v1` và `CheckoutCreated.v1`, `BookingExpired.v1`, `PaymentBookingResult.v1` vẫn đến `payment.booking.v1`.
3. Khi đủ binding trên, dùng `DELETE` trên chính đường dẫn binding ở bước 2, nối thêm `/` và `properties_key` đã mã hóa URL của từng binding cũ có khóa `#` hoặc khóa của một trong bốn saga event. Nếu còn binding ngoài danh sách dự kiến, đối chiếu cấu hình trước khi gỡ. Giữ nguyên queue, chính sách DLX, volume và các delivery đang chờ. Không purge queue, xóa queue hoặc tạo queue thay thế.
4. Đọc lại danh sách binding và xác nhận còn đúng 18 khóa. Theo dõi publish confirms, backlog, DLQ và watermark của năm nguồn. Sau khi đủ snapshot, worker ACK các business event đã nhận trước đó mà không tạo dòng inbox. Thay đổi binding chỉ áp dụng cho các lần định tuyến mới.

## DLQ replay

`reporting.dead.v1` lưu poison từ queue `reporting.bootstrap.v1` qua policy DLX. Consumer không có quyền publish lại hoặc xóa queue. Operator đọc envelope/reason, kiểm tra owner payload/generation/revision, sửa lỗi code/config hoặc envelope có bằng chứng, ghi ReplayAudit actor/reason. Replay **giữ event_id gốc**. Với fact hoặc checkpoint, chờ inbox `reporting.facts.v1` commit rồi ACK bản dead delivery. Với heartbeat, xác nhận consumer ACK và theo dõi watermark. Gửi duplicate phải giữ nguyên projection. Event cùng entity/version nhưng khác payload tiếp tục bị từ chối; muốn thay đổi nghiệp vụ phải sửa ở owner và phát revision mới.

`scripts/migration/smoke_reporting_dlq.py` minh họa đúng luồng trên bằng fact kỹ thuật hiện có, không tạo đơn/tiền/vé. Script cần operator AMQP credential chỉ trong job riêng; không đưa credential đó vào Reporting API/consumer runtime. `scripts/migration/smoke_final_outages.py` kiểm chứng stale và recovery. Không purge DLQ còn chưa xử lý để lấy kết quả queue rỗng.

## Retention

Mỗi lệnh dùng DB của service được chọn. Đặt thời hạn outbox và inbox theo cửa sổ replay, đối soát và backup/restore. Đặt thời hạn snapshot đủ cho bootstrap và repair đang chạy. Ví dụ dưới đây minh họa cú pháp với Booking và Reporting. Chọn giá trị theo thời hạn đã xác nhận cho môi trường trước khi áp dụng.

```powershell
docker compose --env-file .env.microservices -f compose.yml run --rm --no-deps booking-report-source python -m cinema_platform.reporting_retention source --outbox-days 30 --snapshot-days 7
docker compose --env-file .env.microservices -f compose.yml run --rm --no-deps reporting-service python -m cinema_platform.reporting_retention reporting --inbox-days 30
```

Lặp lệnh nguồn cho `payment-report-source`, `catalog-report-source`, `cinema-report-source` và `review-report-source`. Lệnh mặc định in điểm cắt UTC và số dòng đủ điều kiện. Thêm `--apply` để xóa theo lô. Số dòng thực tế có thể thay đổi nếu có thao tác đồng thời. Chạy lại để xử lý các dòng đang bị khóa hoặc tiếp tục sau khi job bị gián đoạn.

Outbox dùng `published_at` và chỉ dọn fact/checkpoint của Reporting đã `PUBLISHED`. Inbox dùng `processed_at` của consumer `reporting.facts.v1`. Snapshot dùng `created_at` và xóa kèm các dòng con. Các thao tác dọn giữ nguyên tombstone, revision, projection và replay audit. Sau khi hết thời hạn inbox, guard version của fact và checkpoint vẫn xử lý replay cũ. Legacy archive có quy trình riêng trong runtime runbook.
