# Cinema Booking — Cấu trúc microservices (30 thực thể chính)

> **Ghi chú phiên bản:** Ngày cập nhật 01/12/2026. Cập nhật ranh giới service theo thiết kế mục tiêu `#113`–`#119` (30 lớp thực thể nghiệp vụ chính; code và migration `#113`–`#119` đang được triển khai từ nền M10). Inventory lịch sử được giữ trong Git tại [commit 7d31b45](https://github.com/thehung1406/Cinema_Booking/blob/7d31b452d6ae0b05b8fa946759c5945c9805733e/PROJECT_STRUCTURE_MICROSERVICES.md). [Kế hoạch](MICROSERVICES_MIGRATION_PLAN.md), [kết quả M10](docs/migration/reporting-phase.md), [đợt dọn source](docs/migration/backend-removal.md).

## Cây dự án

```text
apps/web/                         React/Vite, Nginx SPA + /api proxy
gateway/                          FastAPI HTTP gateway/composition
services/
  identity-service/               Role, Permission, RolePermission, User, login sessions và rotating refresh cookie
  catalog-service/                Film, Genre, Format, FilmGenre, FilmFormat, FoodItem, ComboItem (#116 bỏ bảng phụ)
  cinema-service/                 Theater, RoomType (#113), CinemaRoom, SeatType, Seat, Showtime (#117 bỏ worker/operations)
  booking-service/                Booking, Ticket (#114), BookingFoodItem, SeatStatus (#115 Redis hold + optimistic lock, #118)
  payment-service/                Payment — 1 bảng duy nhất cho giao dịch VNPay (#119)
  review-service/                 Review/moderation/sentiment, DB-backed inference worker
  ai-service/                     AIConversation/AIMessage/KnowledgeDocument/KnowledgeChunk, RAG + Neo4j Graph, /ai/booking/*
  notification-service/           DeliveryJob/inbox và SMTP dispatcher
  reporting-service/              Projection (report_facts), snapshot/checkpoint, báo cáo JSON/CSV
packages/python-platform/         Envelope/auth client/outbox/inbox/report transport
pipelines/knowledge/              Nguồn KB, snapshot PDF/trích xuất và curation đồ thị
pipelines/ml/                     Train/evaluate/data preparation offline
pipelines/models/                 Artifact cảm xúc phim pilot chia sẻ qua Git LFS
pipelines/tests/                  Test dataset/review gate và normalization
model-store/                      Artifact được duyệt; ignored, mount read-only
tests/contracts/                  Web contract, source/build boundary và SQL fence
tests/integration/                Gateway/owner flows, food, broker/SMTP
tests/fixtures/source-schema/     Frozen Alembic DDL 001–016 dùng cho transfer tests
infra/compose/                    Test image + DB/broker độc lập
infra/broker/                     RabbitMQ topology/permissions
scripts/dev/                      Scaffold, credential setup và runtime audit
scripts/migration/                Export owner contracts, backup/restore và drills
contracts/                        Public/private API, event và schema contracts
docs/                             ADR, evidence, thiết kế AI/Graph và runbooks
compose.yml                       Runtime chính (kèm overlay compose.ai-*.yml), project name backend giữ volume cũ
README.md                         Sơ đồ kiến trúc và các luồng nghiệp vụ/dữ liệu chính
RUNNING.md                        Hướng dẫn cài đặt, chạy local, AI/KB/LFS và kiểm thử
```

Compose project name `backend` là namespace Docker đã dùng để đặt tên volume/container; nó không yêu cầu thư mục ứng dụng cùng tên. Không đổi namespace tùy tiện trên môi trường có dữ liệu.

## Ranh giới service

| Owner | API local | Dữ liệu và việc được ghi |
| --- | --- | --- |
| Notification | 8081 | `DeliveryJob`, inbox; dispatcher giữ SMTP credential |
| AI | 8082 | `AIConversation`/`AIMessage`, `KnowledgeDocument`/`KnowledgeChunk` (PostgreSQL), Neo4j Graph (overlay), Redis rate limit; gọi owner HTTP read-only và chuyển tiếp `/ai/booking/*` theo JWT người dùng |
| Review | 8083 | `Review`, `ReviewSentiment`, moderation; `review-worker` đọc DB-backed queue trong `review-db` |
| Identity | 8084 | `User`, `Role`, `Permission`, `RolePermission`, revocable sessions và rotating refresh token (`HttpOnly` cookie); `identity-redis` rate limit |
| Catalog | 8085 | `Film`/`Genre`/`Format`/`FilmGenre`/`FilmFormat`, `FoodItem`/`ComboItem` (#116 bỏ `schedule_bindings` và `food_quotes`) |
| Cinema | 8086 | `Theater`/`RoomType`/`CinemaRoom`/`SeatType`/`Seat`/`Showtime` (#113, #117 bỏ `sales_publications`/`cinema_operations`/`cinema-worker`) |
| Booking | 8087 | `Booking`, `Ticket` (#114), `BookingFoodItem`, `SeatStatus` (`AVAILABLE\|BOOKED` + `version`); giữ ghế tạm 10 phút trên `booking-redis` (#115, #118) |
| Payment | 8088 | `Payment` — 1 bảng duy nhất lưu checkout snapshot, giao dịch VNPay và fulfillment (#119) |
| Reporting | 8089 | `Projection` (`report_facts`), source state và reporting inbox |

Mỗi service có DB/tài khoản riêng, Alembic và package riêng; giao tiếp nội bộ xác thực bằng per-service `X-Service-Key`. `main.py` khởi tạo app/lifespan/middleware; `router/` giữ endpoint và HTTP dependency. Business logic không được đưa vào package kỹ thuật chung hoặc import ORM của owner khác.

## Luồng chính

Web gọi gateway 8080. Identity cấp/kiểm tra JWT access token, xoay vòng refresh token trong `HttpOnly` cookie, session và quyền hiện hành. Cinema quản lý rạp, loại phòng (`RoomType`), phòng, ghế, suất chiếu và kiểm tra đồng bộ qua HTTP với Booking trước khi sửa cấu hình đang bán (#117). Booking giữ ghế tạm 10 phút trên `booking-redis` bằng Lua script nguyên tử, đọc giá/món từ Catalog rồi tạo `Booking` + `Ticket` (đã gộp `BookingDetail`) + `BookingFoodItem`, kiểm soát trùng ghế bền vững bằng `SeatStatus` (`AVAILABLE|BOOKED` + optimistic lock `version`) (#114, #115, #118) và phát `CheckoutCreated`. Payment xác minh VNPay, ghi kết quả trên bảng `Payment` duy nhất kèm outbox `PaymentCaptured` trong 1 transaction (#119); Booking nhận capture, khóa/cập nhật `SeatStatus` và phát hành `Ticket` rồi trả `PaymentBookingResult` và `BookingConfirmed`/`BookingConfirmationEmailRequested`. Notification nhận private email snapshot sau xác nhận và gửi SMTP ngoài transaction.

Reporting bootstrap từ 5 frozen owner HTTP snapshots và nhận full facts/checkpoints/heartbeats qua RabbitMQ. Request báo cáo chỉ đọc Reporting DB và hỏi quyền Identity; `as_of`, watermark và stale thể hiện eventual consistency. Mỗi capture worker chỉ có DSN của chính owner đó.

AI đọc Catalog/Cinema/Booking/Identity/Review bằng private fixed-origin HTTP APIs (và Payment status bằng JWT người dùng cho `get_my_booking`), gọi Responses API qua HTTPS (`AI_LLM_PROVIDER=openai`, mặc định tắt) cho Function Calling có giới hạn (`react_lookup`, tối đa 3 bước chỉ đọc, fallback Structured JSON), Rule + LLM Planner, RAG + Neo4j Knowledge Graph và proxy đặt vé trong chat (`/ai/booking/hold|release|checkout`) chỉ chạy khi người dùng xác nhận trên UI. API không train model. `review-worker` dùng image/dependency ML riêng, poll hàng đợi trong `review-db` (`FOR UPDATE SKIP LOCKED` + lease), chỉ nhận artifact đã duyệt read-only (hỗ trợ fallback model khi độ tin cậy thấp và chỉ thay khi fallback tin cậy cao hơn); mặc định `compose.yml` giữ sentiment tắt và có thể bật 2 artifact pilot phim qua `compose.ai-sentiment-demo.yml`.

## Vận hành và kiểm thử

[Runbook runtime](docs/runbooks/final-runtime.md) hướng dẫn migrate, Identity bootstrap trên DB rỗng, Reporting bootstrap trước khi bật consumer, health và phục hồi. Root Compose chạy runtime, các overlay chuyển tiếp đã bỏ. Web tại http://127.0.0.1:5173, gateway tại http://127.0.0.1:8080/api.

`infra/compose/Dockerfile.tests` cài 9 owner packages và dependencies kiểm thử; job `service-tests` không chứa ứng dụng cũ. Source DDL fixture chỉ khởi tạo PostgreSQL test để xác minh copy/checksum/sequence/fence; không nằm trong runtime. OpenAPI/schema/import snapshots lịch sử giữ nguyên, exporter hiện hành chỉ import owner contracts. [Ma trận test đã chuyển/nghỉ dùng](docs/migration/retired-monolith-tests.json) giải thích thay đổi số lượng test.

Database/backup nguồn vẫn giữ archive theo thời hạn; xóa code không xóa dữ liệu hay volume. Secret local bị ignore và không vào image/PR. Production provider/SMTP, TLS/monitoring, model đã đánh giá và capacity/SLA thực tế được cấu hình trên môi trường đích.
