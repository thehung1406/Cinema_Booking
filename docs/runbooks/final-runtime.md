# Runtime cuối — 8 owner

Root `compose.yml` thay bộ overlay chuyển đổi. Project mặc định vẫn là `backend`, giữ nguyên tên volume/network `backend_*` hiện có. Volume/network theo project của Compose, cho phép một bản thử mới dùng project riêng mà không đụng dữ liệu cũ. Không đổi project name khi dùng dữ liệu đã cutover. `.env.microservices` và broker definitions là private; không in `docker compose config` chứa secret vào log chia sẻ. `python scripts/dev/audit_runtime.py` chỉ xuất kết quả audit đã lược giá trị. Profile AI cho máy mới ở [AI_PORTABLE_SETUP.md](../AI_PORTABLE_SETUP.md).

Ứng dụng monolith và 10 overlay chuyển tiếp đã xóa khỏi working tree. Schema nguồn dùng kiểm thử nằm ở `tests/fixtures/source-schema`, không thuộc runtime. [Chi tiết](../migration/backend-removal.md).

## Khởi tạo mới

Quy trình này chỉ dành cho DB mới rỗng. DB nguồn đang có dữ liệu phải đi qua transfer/fence theo từng runbook M2–M9, không seed/ghi đè. Đặc biệt Booking initializer từ chối tự bàn giao ledger payment legacy không rỗng.

1. Chạy `python scripts/dev/prepare_messaging.py` tại root. Script tạo hoặc bổ sung credential (bao gồm `GATEWAY_SERVICE_KEY`), giữ giá trị/password hash đang có; không dùng `--test` cho runtime chính.
2. Trong ignored `.env.microservices`, bật `IDENTITY_WRITES_ENABLED`, `CATALOG_WRITES_ENABLED`, `CINEMA_WRITES_ENABLED`, `BOOKING_WRITES_ENABLED`, `PAYMENT_WRITES_ENABLED`, `REVIEW_WRITES_ENABLED`, `AI_WRITES_ENABLED` thành `true`, và điền `AI_OPENAI_API_KEY` (vì `AI_LLM_PROVIDER=openai` bật mặc định; đặt `disabled` nếu chạy không có khóa). Cấu hình merchant/SMTP theo nhu cầu môi trường; Mailpit là mặc định local. Không chuyển source DB/JWT/SMTP secret sang mọi service.
3. Build và khởi động APIs/DB/migrate:

```powershell
docker compose --env-file .env.microservices -f compose.yml build
docker compose --env-file .env.microservices -f compose.yml up -d
python scripts/dev/audit_runtime.py
```

4. Tạo RBAC và admin đầu tiên bằng CLI chỉ hoạt động trên Identity DB rỗng:

```powershell
docker compose --env-file .env.microservices -f compose.yml run --rm --no-deps identity-service python -m identity_service.bootstrap
```

CLI hỏi username/email/name và password hai lần, không nhận password qua command line, không sửa tài khoản/RBAC có sẵn. Không chạy trên DB đã transfer. Sau đó mọi quản trị dùng đăng nhập/quyền bình thường, khách đăng ký nhận vai trò USER.

Xác nhận 8 API healthy và gateway `/health/ready`. Web tại http://127.0.0.1:5173. Đăng nhập admin để nhập Catalog/Cinema qua gateway; không tạo seed tài chính giả. Sau khi khởi tạo xong, lệnh `up -d` là đường khởi động thường xuyên.

## Nâng cấp từ bản trước `#120` (bỏ `reporting-service`)

1. Chạy `python scripts/dev/prepare_messaging.py` để tạo `GATEWAY_SERVICE_KEY` / `GATEWAY_SERVICE_KEY_SHA256` cùng `infra/broker/.runtime/definitions.json` đã bỏ queue, user, permission, policy và binding của Reporting.
2. Build image mới và triển khai lại toàn bộ stack 8 service (bao gồm `gateway`, các API, relay/worker và các job `*-migrate` chạy `alembic upgrade head` cho Booking `booking_011`, Cinema `cinema_010`, Catalog `catalog_007`, Review `review_006` và Payment `payment_007` để gỡ trigger, view `reporting_export`, bảng `report_*` và bản ghi outbox reporting cũ):

```powershell
docker compose --env-file .env.microservices -f compose.yml build
docker compose --env-file .env.microservices -f compose.yml up -d
```

   Không dùng `--remove-orphans` nếu vẫn giữ container archive để đối soát/rollback.
3. Sau khi `gateway` mới và 8 service đã lên thay thế bản cũ, dừng các container Reporting còn chạy từ bản trước (`reporting-service`, `reporting-worker`, `reporting-bootstrap`, `reporting-db`, `booking-report-source`, `payment-report-source`, `catalog-report-source`, `cinema-report-source`, `review-report-source`), ví dụ với project mặc định `backend`:

```powershell
docker stop backend-reporting-service-1 backend-reporting-worker-1 backend-reporting-db-1 backend-booking-report-source-1 backend-payment-report-source-1 backend-catalog-report-source-1 backend-cinema-report-source-1 backend-review-report-source-1
```

4. Trên broker RabbitMQ hiện hữu, import `definitions.json` mới và **thu hồi tường minh** tài khoản, policy và queue cũ (`import_definitions` chỉ thêm/cập nhật, không tự xóa user, policy hoặc queue đang tồn tại):

```powershell
docker compose --env-file .env.microservices -f compose.yml exec -T rabbitmq rabbitmqctl import_definitions /etc/rabbitmq/definitions.json
foreach ($u in @("reporting-consumer","reporting-publisher-booking","reporting-publisher-payment","reporting-publisher-catalog","reporting-publisher-cinema","reporting-publisher-review")) {
    docker compose --env-file .env.microservices -f compose.yml exec -T rabbitmq rabbitmqctl delete_user $u
}
docker compose --env-file .env.microservices -f compose.yml exec -T rabbitmq rabbitmqctl clear_policy -p /cinema-public reporting-bootstrap-dlx
docker compose --env-file .env.microservices -f compose.yml exec -T rabbitmq rabbitmqctl delete_queue -p /cinema-public reporting.bootstrap.v1
docker compose --env-file .env.microservices -f compose.yml exec -T rabbitmq rabbitmqctl delete_queue -p /cinema-public reporting.dead.v1
```

   Kiểm tra lại bằng `rabbitmqctl list_users`, `rabbitmqctl list_policies -p /cinema-public` và `rabbitmqctl list_queues -p /cinema-public` để chắc chắn không còn user `reporting-*`, policy `reporting-bootstrap-dlx` hay queue `reporting.*`.
5. Xác minh sau nâng cấp:
   - Chạy `python scripts/dev/audit_runtime.py` và kiểm tra 8 API cùng `gateway` (`/health/ready`) đều `healthy`.
   - Gọi `GET /api/admin/reports?start_date=<YYYY-MM-DD>&end_date=<YYYY-MM-DD>` và `GET /api/admin/reports.csv?start_date=<YYYY-MM-DD>&end_date=<YYYY-MM-DD>` qua `gateway` với bearer token admin có quyền `reports.view`, xác nhận HTTP `200`, đúng cấu trúc báo cáo và không còn gọi `reporting-service`.

## Nâng cấp Booking bốn bảng và Cinema live reads

Triển khai đồng bộ `booking_010` và `cinema_009` theo [runbook cutover #118](booking-four-tables.md). Dừng ghi ngắn, drain hold/checkout/payment trước migration. Cinema cung cấp cấu hình hiện hành qua HTTP; Booking lưu lịch sử trực tiếp trên đơn/vé. UI chỉ còn Mở/Đóng. Sau khi drop bảng, recovery dùng bộ backup và phiên bản cũ đồng bộ.

## Cấu hình và quyền

Mỗi service chỉ có own DB owner credential. Gateway chỉ giữ `GATEWAY_SERVICE_KEY` để gọi `/internal/v1/auth/introspect` trên Identity và các endpoint thống kê nội bộ trên Booking, Cinema, Catalog, Review; không giữ credential DB hay signing key. JWT signing key ring chỉ Identity; VNPay merchant key chỉ Payment API; SMTP password chỉ Notification dispatcher. RabbitMQ publisher/consumer có permission theo vai trò và topic producer cụ thể. Root runtime không dùng broad `env_file` trên service.

Compose mặc định chạy Neo4j, `ai-embedding` (E5 CPU), job `ai-vector-index` (backfill vector vào `ai-db` dùng `pgvector/pgvector:0.8.0-pg15`, chiến lược `hybrid`), LLM `openai` và hai mô hình cảm xúc thử nghiệm. Trên máy mới, chạy `git lfs pull` và `python scripts/ai/check_sentiment_models.py` trước khi khởi động. Nếu nâng cấp volume `aidata` cũ từ `postgres:15-alpine` sang image `pgvector` (khác collation glibc/musl), chạy `docker compose --env-file .env.microservices exec ai-db reindexdb -U ai_owner -d cinema_ai` ngay sau lần chuyển image đầu tiên. Xem [cách nạp đồ thị](../AI_GRAPH_DEMO.md), [kiến trúc AI](../AI_ARCHITECTURE.md) và [cấu hình phân tích cảm xúc](../../pipelines/models/sentiment-demo/README.md#chạy-trong-ứng-dụng). Các lần chạy sau dùng lại dữ liệu trong volume và các tệp mô hình chỉ đọc.

## Giám sát và diễn tập

Theo dõi health/readiness, queue depth/consumer count, outbox pending/failed age, DLQ và reconciliation cases Payment.

Khi `CATALOG_WRITES_ENABLED=true`, mỗi tiến trình Catalog xóa tối đa 1.000 quote đã hết hạn ít nhất 7 ngày mỗi phút. Log `Expired quotes purged` ghi số dòng đã xóa. Khi gặp lỗi DB, `Quote cleanup deferred` ghi loại lỗi và tiến trình thử lại ở lượt kế tiếp. Chế độ bảo trì `CATALOG_WRITES_ENABLED=false` dừng cả cleanup và ghi qua API. Snapshot món và giá trong Booking vẫn dùng được sau khi Catalog xóa quote.

`scripts/migration/smoke_final_outages.py` điều phối local Identity/AI outage với marker host. Chỉ chạy có cửa sổ bảo trì và operator role đúng DB/broker. Không dùng fixture tiền giả trên runtime thật.

## Backup, restore và archive

Backup từng DB owner kèm revision/checksum, RabbitMQ durable topology/data và private config được bảo quản riêng. Dùng [backup/restore procedure](backup-restore.md), restore vào DB độc lập trước, đối chiếu số tiền/vé và all-table checksums. Không restore đè DB đang ghi. Không chạy initializer trên dữ liệu lịch sử.

Local cutover đã dừng `fastapi_app`, source `postgres`, source `redis`, `celery_worker`, `celery_beat`, `flower`, `pgadmin`, `backend-outbox-relay-1`; restart policy đều `no`. Database writer fences vẫn giữ. Giữ archive tối thiểu 30 ngày (từ 02/11/2026), backup tách khỏi volume và kiểm chứng restore trước khi lập đợt xóa riêng. Không chạy `down -v`, `--remove-orphans` hay source Compose để dọn tùy tiện.
