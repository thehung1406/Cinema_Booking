# Cài đặt, chạy, kiểm thử và vận hành

Xem thêm: [Tổng quan](README.md) · [Kiến trúc & hợp đồng](docs/ARCHITECTURE.md) · [Hệ thống AI & RAG](docs/AI.md)

## 1. Yêu cầu và chạy local

Cần **Docker Compose v2** và **Python 3.11+** trên host. Cài **Node 22** nếu phát triển hoặc kiểm thử web ngoài container.

Project Compose mặc định là `backend` (giữ nguyên volume `backend_*`). **Không đổi project name** và tránh `down -v` / `--remove-orphans` trên môi trường đã có dữ liệu. File `.env.microservices` và broker definitions là private, không commit.

### Khởi động nhanh (môi trường đã khởi tạo)

```powershell
docker compose --env-file .env.microservices -f compose.yml up -d
python scripts/dev/audit_runtime.py
```

| Địa chỉ local | Thành phần |
| --- | --- |
| `http://127.0.0.1:5173` | Web (React/Vite qua Nginx proxy `/api`) |
| `http://127.0.0.1:8080/api` | API Gateway (`/health/live`, `/health/ready`) |
| `http://127.0.0.1:8025` | Mailpit (hộp thư local, không gửi ra Internet) |
| `127.0.0.1:8081`–`8089` | Notification, AI, Review, Identity, Catalog, Cinema, Booking, Payment, Reporting (nền M10) |

### Khởi tạo mới từ DB rỗng

Chỉ dùng trên volume mới rỗng; không chạy trên DB đã có dữ liệu.

1. Tạo credential và cấu hình private:
   ```powershell
   python scripts/dev/prepare_messaging.py
   ```
   Trong `.env.microservices`, bật các cờ `*_WRITES_ENABLED=true` cho các service nghiệp vụ (giữ `REPORTING_WRITES_ENABLED=false` cho bước bootstrap nếu đang chạy nền M10). Cấu hình VNPay/SMTP/AI theo môi trường.
2. Build và khởi chạy DB, migrate và các owner API:
   ```powershell
   docker compose --env-file .env.microservices -f compose.yml build
   docker compose --env-file .env.microservices -f compose.yml up -d rabbitmq mailpit identity-service catalog-service cinema-service booking-service payment-service review-service ai-service notification-api reporting-service
   ```
3. Tạo RBAC và tài khoản admin đầu tiên (chỉ chạy được trên Identity DB rỗng):
   ```powershell
   docker compose --env-file .env.microservices -f compose.yml run --rm --no-deps identity-service python -m identity_service.bootstrap
   ```
4. Nếu chạy nền M10 có `reporting-service`, bootstrap snapshot trước khi bật consumer:
   ```powershell
   docker compose --env-file .env.microservices -f compose.yml --profile migration run --rm --no-deps reporting-bootstrap
   ```
   Sau khi đối chiếu đủ 5 nguồn, đặt `REPORTING_WRITES_ENABLED=true` rồi chạy `up -d` và `python scripts/dev/audit_runtime.py`.

### Phát triển riêng Web hoặc Gateway ngoài Docker

- **Web (`apps/web/`):** React 19, Vite 6, React Router 7, Tailwind 4, Axios (`VITE_API_BASE_URL=/api`).
  ```powershell
  cd apps/web
  npm ci
  npm run dev
  ```
- **Gateway (`gateway/`):**
  ```powershell
  python -m pip install -r gateway/requirements-dev.txt
  python -m uvicorn gateway.app.main:app --host 127.0.0.1 --port 8080 --no-proxy-headers --no-access-log
  ```
  Trong Docker Compose, Gateway chỉ tin `X-Forwarded-For` từ IP Nginx trên mạng `web-edge` (cấu hình `WEB_EDGE_SUBNET`, `WEB_EDGE_DYNAMIC_RANGE`, `WEB_PROXY_IPV4` nếu trùng subnet mạng host).

## 2. Chạy AI, Knowledge Base, Neo4j và Sentiment demo

Chi tiết đầy đủ về kiến trúc, dữ liệu và kịch bản kiểm chứng ở [`docs/AI.md`](docs/AI.md).

- **Chatbot profile nhẹ trên máy mới (`compose.ai-local.yml`):**
  ```powershell
  python scripts/ai/local_stack.py prepare
  # Đặt AI_LLM_PROVIDER=openai và AI_OPENAI_API_KEY trong .env.microservices (hoặc disabled)
  python scripts/ai/local_stack.py up
  python scripts/ai/local_stack.py status
  python scripts/ai/local_stack.py admin
  python scripts/ai/local_stack.py references
  python scripts/ai/local_stack.py demo
  ```
- **Khôi phục Knowledge Base từ snapshot Git:**
  ```powershell
  python scripts/ai/restore_knowledge.py --check
  python scripts/ai/restore_knowledge.py
  ```
  Sau đó nạp 3 file JSON vào `ai-service` và duyệt tại `/admin/documents` (quyền `knowledge.manage`).
- **Đồ thị tri thức Neo4j:** ghép thêm `-f compose.ai-graph.yml` (cần `AI_GRAPH_PASSWORD`, `AI_GRAPH_RELEASE_ID`); xem lệnh nạp Cypher trong [`docs/AI.md`](docs/AI.md#c-đồ-thị-tri-thức-neo4j).
- **Mô hình cảm xúc phim (Git LFS):**
  ```powershell
  git lfs install
  git lfs pull
  python scripts/ai/check_sentiment_models.py
  docker compose --env-file .env.microservices -p backend -f compose.yml -f compose.ai-sentiment-demo.yml up -d --no-deps --build --wait review-service review-worker
  ```
  Chạy riêng `compose.yml` giữ phân tích cảm xúc ở trạng thái `disabled`.

## 3. Kiểm thử

### Backend, contracts và inference smoke (Docker)

```powershell
python scripts/dev/prepare_messaging.py --test
docker compose -p cinema-migration-tests -f infra/compose/compose.migration-tests.yml run --build --rm service-tests
docker compose -p cinema-migration-tests -f infra/compose/compose.migration-tests.yml --profile verification run --build --rm review-inference-smoke
docker compose -p cinema-migration-tests -f infra/compose/compose.migration-tests.yml down
```

### Gateway và Frontend

```powershell
python -m pytest gateway/tests -q

cd apps/web
npm ci
npm test
npm run lint
npm run build
```

## 4. Vận hành, bảo mật và khắc phục sự cố

### Nguyên tắc bảo mật credential

- Mỗi service chỉ có DB owner credential riêng; không dùng broad `env_file` chung.
- Giao tiếp nội bộ `/internal/v1/*` xác thực bằng per-service `X-Service-Key` (≥ 32 ký tự, so sánh `compare_digest`, lưu dạng SHA-256 caller map trong `compose.yml`). Gateway luôn chặn `/api/internal/*`.
- JWT signing key ring chỉ ở Identity; VNPay merchant key chỉ ở Payment; SMTP credential chỉ ở Notification dispatcher.
- Không xoay vòng credential bằng cách xóa `.env.microservices` khi volume broker/DB còn giữ mật khẩu cũ.

### Giám sát và xử lý Notification / Outbox

- Trạng thái delivery: `PENDING → PROCESSING → SENT`, lỗi quá số lần chuyển `DEAD` (lịch sử trong `delivery_attempts`). Gửi SMTP theo cơ chế *at-least-once* kèm `Message-ID` cố định theo đơn để truy vết.
- Kiểm tra hàng đợi RabbitMQ (không in nội dung email):
  ```powershell
  docker compose --env-file .env.microservices -f compose.yml exec rabbitmq rabbitmqctl -q list_queues -p /cinema-private name messages_ready messages_unacknowledged
  ```
- **Retry job `DEAD` có audit** (yêu cầu `OPERATOR_SERVICE_KEY` và bearer token ADMIN có quyền `notifications.manage` trong biến môi trường `CINEMA_ADMIN_TOKEN`):
  ```powershell
  $runtimeKeys = Get-Content .env.microservices -Raw | ConvertFrom-StringData
  $headers = @{
    'X-Service-Key' = $runtimeKeys.OPERATOR_SERVICE_KEY
    Authorization   = "Bearer $env:CINEMA_ADMIN_TOKEN"
  }
  Invoke-RestMethod -Uri 'http://127.0.0.1:8081/internal/v1/deliveries/summary' -Headers $headers
  $body = @{ reason = 'Đã sửa cấu hình SMTP' } | ConvertTo-Json
  Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:8081/internal/v1/deliveries/JOB_UUID/retry' -Headers $headers -ContentType 'application/json' -Body $body
  ```
- Payload hỏng trong DLQ (`notification.email.dead.v1`) phải kiểm tra nguyên nhân ở producer trước, không replay hàng loạt hoặc đổi `event_id` để vượt qua dedup.

### Backup và restore DB theo owner

Dừng writer/worker của service liên quan trước khi chụp, sau đó chạy từ root:

```powershell
./scripts/migration/backup-restore.ps1 -Container backend-booking-db-1
```

Script thực hiện `pg_dump` custom format vào `tmp/db-backups/` (gitignored), tạo DB thử nghiệm mới `cinema_restore_test_*`, chạy `pg_restore --exit-on-error`, so sánh revision/số bảng/row count/checksum từng bảng và ghi `latest-manifest.json`. Không dùng `pg_restore --clean` đè trực tiếp lên DB đang chạy.

### Lưu ý khi sự cố và nâng cấp

- **Nâng cấp schema:** dừng relay/worker liên quan → chạy `alembic upgrade head` cho từng owner DB → khởi động lại API trước khi bật worker/relay.
- **Sự cố Payment đã có callback thật:** ưu tiên sửa tiến (forward repair) có đối soát provider, không khôi phục đè DB làm mất bản ghi thanh toán.
- **Giữ archive:** không chạy `docker compose down -v` trên môi trường dữ liệu thật; chỉ dọn dữ liệu archive sau khi đã backup ngoài volume và kiểm chứng restore.
