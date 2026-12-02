# Kiến trúc hệ thống & Hợp đồng nội bộ

> **Ghi chú phiên bản (01/12/2026):** Mô tả thiết kế mục tiêu **8 microservices / 29 lớp thực thể nghiệp vụ chính (`#113`–`#120`)**; mã nguồn và migration đang được cập nhật từ nền M10. Lịch sử chi tiết các giai đoạn M1–M10 và ADR cũ vẫn được lưu đầy đủ trong Git history.

Xem thêm: [Tổng quan](../README.md) · [Chạy & vận hành](../RUNNING.md) · [Hệ thống AI & RAG](AI.md)

## 1. Cấu trúc thư mục dự án

```text
apps/web/                         React 19 / Vite 6, Nginx SPA + /api proxy
gateway/                          FastAPI HTTP gateway & composition (/admin/catalog, /admin/reports)
services/
  identity-service/               Role, Permission, RolePermission, User, login sessions, rotating refresh cookie
  catalog-service/                Film, Genre, Format, FilmGenre, FilmFormat, FoodItem, ComboItem (#116)
  cinema-service/                 Theater, RoomType (#113), CinemaRoom, SeatType, Seat, Showtime (#117)
  booking-service/                Booking, Ticket (#114), BookingFoodItem, SeatStatus (#115, #118) + Redis hold
  payment-service/                Payment — 1 bảng duy nhất lưu giao dịch VNPay & fulfillment (#119)
  review-service/                 Review, ReviewSentiment, moderation, DB-backed inference worker
  ai-service/                     AIConversation, AIMessage, KnowledgeDocument, KnowledgeChunk, RAG + Neo4j
  notification-service/           DeliveryJob, inbox, SMTP dispatcher
packages/python-platform/         Envelope, auth client, outbox/inbox transport dùng chung
pipelines/
  knowledge/                      Nguồn KB, snapshot PDF/trích xuất và curation đồ thị
  ml/                             Huấn luyện, đánh giá và chuẩn bị dữ liệu offline
  models/sentiment-demo/          Artifact cảm xúc phim pilot (Git LFS)
  tests/                          Test dataset, review gate và protocol
contracts/                        Public OpenAPI (contracts/openapi/) & event JSON schemas (contracts/events/)
infra/                            Compose test, RabbitMQ topology/permissions
scripts/                          dev/, migration/, ai/
tests/                            contracts/, integration/, fixtures/source-schema/
compose.yml                       Runtime chính (kèm overlay compose.ai-*.yml), project name mặc định: backend
```

## 2. Ranh giới 8 Microservices

Mỗi service sở hữu PostgreSQL DB, tài khoản DB, Alembic migration và package độc lập. Giao tiếp nội bộ `/internal/v1/*` bắt buộc qua fixed-origin HTTP với per-service `X-Service-Key` (≥ 32 ký tự); Gateway luôn chặn `/api/internal/*`. Không có FK xuyên DB hay import ORM của owner khác; business logic không đặt trong `packages/python-platform`.

| Service | Cổng | Dữ liệu sở hữu | Trách nhiệm chính |
| --- | :---: | --- | --- |
| **Notification** | `8081` | `DeliveryJob`, inbox | Nhận yêu cầu gửi email từ `/cinema-private`, gửi SMTP ngoài transaction theo cơ chế *at-least-once*. |
| **AI** | `8082` | `AIConversation`, `AIMessage`, `KnowledgeDocument`, `KnowledgeChunk`, `ai-redis`, Neo4j (tùy chọn) | Trợ lý tra cứu read-only qua owner HTTP, RAG + Neo4j Graph, proxy `/ai/booking/*` theo JWT người dùng. |
| **Review** | `8083` | `Review`, `ReviewSentiment` | Đánh giá phim, kiểm duyệt, hàng đợi suy luận DB-backed (`FOR UPDATE SKIP LOCKED` + lease) cho `review-worker`. |
| **Identity** | `8084` | `User`, `Role`, `Permission`, `RolePermission`, sessions, `identity-redis` | HS256 key ring, rotating refresh cookie (`HttpOnly`), introspection không cache (timeout 5s, fail-closed `503`). |
| **Catalog** | `8085` | `Film`, `Genre`, `Format`, `FilmGenre`, `FilmFormat`, `FoodItem`, `ComboItem` | Danh mục phim/đồ ăn; xóa mềm phim (`deleted_at`); bỏ `schedule_bindings` và `food_quotes` (`#116`). |
| **Cinema** | `8086` | `Theater`, `RoomType`, `CinemaRoom`, `SeatType`, `Seat`, `Showtime` | Quản lý rạp, phòng, sơ đồ ghế, suất chiếu; kiểm tra đồng bộ HTTP với Booking trước khi sửa cấu hình đang bán (`#117`). |
| **Booking** | `8087` | `Booking`, `Ticket`, `BookingFoodItem`, `SeatStatus`, `booking-redis` | Giữ ghế 10 phút trên Redis, tạo đơn/snapshot vé & đồ ăn, cấp vé khi thanh toán xác nhận, check-in (`ISSUED → USED`). |
| **Payment** | `8088` | `Payment` (1 bảng duy nhất + outbox/inbox) | Xác minh chữ ký HMAC-SHA512 VNPay, phát `PaymentCaptured.v1` và ghi kết quả fulfillment (`#119`). |

## 3. Cơ chế chống trùng ghế (`#115`, `#118`)

Booking Service tách rõ **giữ ghế tạm thời** (Redis) và **sở hữu ghế bền vững** (PostgreSQL):

- **Giữ ghế tạm thời (`booking-redis`, TTL 10 phút / `BOOKING_HOLD_SECONDS=600`):** Xử lý nguyên tử bằng **Lua script**. Một yêu cầu kiểm tra toàn bộ danh sách ghế của suất chiếu: nếu chưa có ghế nào bị người khác giữ hoặc `BOOKED`, Redis ghi khóa cho `user_id`; nếu chỉ 1 ghế xung đột thì từ chối toàn bộ với `409` (không giữ sót ghế lẻ). Hết hạn tự động qua Redis TTL, không cần worker quét DB.
- **Trạng thái bền vững (`seat_status` trong PostgreSQL):** Chỉ lưu `AVAILABLE | BOOKED`, cột `version: int` cho **optimistic locking**, và ràng buộc `UNIQUE (showtime_id, seat_id)`. Đã bỏ bảng `reservations`, `booking_sales_gates` và các cột `hold_by_user_id` / `hold_expired_at`.
- **Tạo đơn (`POST /bookings`):** Kiểm tra khóa giữ trên Redis thuộc đúng user, xác nhận `SeatStatus` chưa `BOOKED`, đọc giá ghế từ Cinema và giá đồ ăn từ Catalog, ghi `Booking` (`PENDING` + `expires_at`), `Ticket` (đã gộp `BookingDetail` theo `#114`), `BookingFoodItem` và outbox `CheckoutCreated.v1` trong 1 transaction.
- **Xác nhận thanh toán (`PaymentCaptured.v1`):** Khóa hàng `Booking`, kiểm tra đơn còn hợp lệ (`PENDING`, chưa hết hạn), cập nhật `SeatStatus` từ `AVAILABLE → BOOKED` kèm `WHERE status = 'AVAILABLE' AND version = :expected_version` dưới `UNIQUE (showtime_id, seat_id)`, chuyển `bookings.status = CONFIRMED` và `tickets.status = ISSUED`. Xung đột hoặc callback đến trễ trả `PaymentBookingResult.v1` với `REJECTED` và không cấp vé trùng.

## 4. Hợp đồng nội bộ và luồng chính

Tất cả endpoint `/internal/v1/*` yêu cầu `X-Service-Key` (sai trả `401`, chưa cấu hình trả `503`), timeout 5 giây, không theo redirect và fail-closed. OpenAPI công khai nằm tại [`contracts/openapi/`](../contracts/openapi/), event JSON Schema nằm tại [`contracts/events/v1/`](../contracts/events/v1/).

### Identity (`identity-service`)
- **JWT & Session:** Chỉ Identity giữ HS256 key ring (chọn khóa qua `kid` allowlist, thuật toán cố định). Access token 15 phút, refresh/session 7 ngày (cấu hình 1–30 ngày). `/auth/login` đặt cookie `refresh_token` (`HttpOnly`, `SameSite=Lax`, `Path=/api/auth`); `/auth/refresh` xoay vòng token theo SHA-256 `refresh_digest` — dùng lại token đã xoay vòng sẽ thu hồi ngay toàn bộ phiên đăng nhập đó. Khóa tài khoản thu hồi mọi phiên.
- **Private API:** `POST /internal/v1/auth/introspect` → Principal v1 (`user_id`, `role`, `is_active`, `permissions`), `POST /internal/v1/auth/context`, `POST /internal/v1/users/profiles` (tối đa 100 IDs). Không trả hash/digest/token và không log payload auth.

### Catalog (`catalog-service`) & Cinema (`cinema-service`)
- **Catalog Private API:** `POST /internal/v1/films/batch` (max 200), `POST /internal/v1/films/search`, `POST /internal/v1/films/matches`, `GET /internal/v1/food-items/resolve`. Sửa thực đơn không ảnh hưởng snapshot lịch sử trong `booking_food_items`.
- **Cinema → Booking đồng bộ (`#117`):** Các thao tác admin (`/admin/theaters`, `/admin/room-types`, `/admin/rooms`, `/admin/seats`, `/admin/prices`, `/admin/showtimes`) chạy đồng bộ, trả kết quả trực tiếp (hoặc `409` khi xung đột). Trước khi sửa/xóa cấu hình đang bán, Cinema gọi Booking xác minh không có ghế `BOOKED` hay đơn đang hoạt động; `Showtime` giữ cờ `sales_acknowledged`. Gateway ghép `/admin/catalog` từ Catalog và Cinema.

### Booking (`booking-service`), Payment (`payment-service`) & Notification (`notification-service`)
- **Saga thanh toán (`#119`):**
  1. `GET Booking /internal/v1/checkouts/{booking_id}` (hoặc event `CheckoutCreated.v1`) cung cấp dữ kiện thanh toán do server tính (`booking_id`, `booking_version`, `amount`, `currency`, `deadline`, `user_id`); không tin số tiền từ client.
  2. Payment xác minh VNPay HMAC-SHA512 (`vnpay-return`, `vnpay-ipn`), cập nhật bảng `payments` (`status = 'PAID'`, `outcome = 'PENDING'`) và phát `PaymentCaptured.v1` trong 1 transaction (`PAID` không bao giờ lùi về `FAILED`/`CANCELLED`).
  3. Booking xử lý `PaymentCaptured.v1` từ `booking.payment.v1`, cấp vé rồi phát `PaymentBookingResult.v1` (về `payment.booking.v1`), `BookingConfirmed.v1` (`/cinema-public`) và `BookingConfirmationEmailRequested.v1` (`/cinema-private`).
  4. Payment cập nhật `payments.outcome` (`CONFIRMED | REJECTED`). Notification nhận yêu cầu từ `/cinema-private` và gửi SMTP bất đồng bộ.
- **Tách vhost RabbitMQ:** `/cinema-public` chỉ chứa sự kiện nghiệp vụ không có PII; `/cinema-private` chứa snapshot email gửi tới Notification. Service không có quyền tự tạo topology (nạp từ definitions).

### Review (`review-service`) & AI (`ai-service`)
- **Review Private API:** `GET /internal/v1/positive-films`, `POST /internal/v1/report-sentiments` (phạm vi tối đa 366 ngày theo giờ Việt Nam). Event `ReviewChanged.v1` và `ReviewSentimentUpdated.v1` dùng full replacement theo `aggregate_version` (không chứa nội dung review hay PII).
- **AI Read API (`AI_DIRECT_READS_ENABLED=true`):** Gọi fixed-origin tới Catalog (`/films/matches`, `/films/batch`, `/films/search`), Cinema (`/theaters/matches`, `/theaters/{id}`), Booking (`/internal/v1/booking-read/context`, `/internal/v1/booking-read/tool`), Review (`/films/positive-trending`) và Payment status bằng JWT người dùng. Công cụ read-only cố định: `search_films`, `get_showtimes`, `get_positive_films`, `get_ticket_prices`, `get_seat_availability`. Thao tác giữ ghế/đặt vé trong chat (`/ai/booking/hold|release|checkout`) chỉ kích hoạt từ hành động xác nhận trên UI.

### Tổng hợp báo cáo quản trị tại Gateway (`#120`)
- Thay cho `reporting-service` và DB projection riêng, Gateway xử lý `/admin/reports` và `/admin/reports.csv` đồng bộ: xác thực `reports.view` qua Identity, sau đó gọi song song (`asyncio.gather`) các endpoint thống kê nội bộ trên `booking-service`, `cinema-service`, `catalog-service` và `review-service` để hợp nhất kết quả JSON/CSV.

## 5. Quyết định kiến trúc còn hiệu lực

- **Gateway làm biên HTTP duy nhất (ADR 0001):** Không giữ DB, signing key hay user session; giữ nguyên raw query VNPay; loại bỏ header giả danh; không tự retry request ghi.
- **Auth tập trung không cache quyền (ADR 0002, 0006):** Mọi service kiểm tra quyền hiện hành qua Identity introspection; thay đổi quyền hoặc khóa tài khoản có hiệu lực ở request kế tiếp.
- **Messaging outbox/inbox & tách PII (ADR 0003):** Dùng transactional outbox + inbox dedup theo `event_id`; tách vhost public/private để bảo vệ thông tin khách hàng.
- **Đơn giản hóa ranh giới dữ liệu (`#113`–`#120`):** Thay thế các cơ chế phức tạp ở giai đoạn chuyển đổi M6–M10 (bảng `food_quotes`/`schedule_bindings`, `cinema_operations`/`sales_publications`, `reservations`/`booking_sales_gates`, 5 bảng đối soát Payment, `reporting-service` CQRS projection — trước đây ở ADR 0004, 0007–0011) bằng HTTP kiểm tra đồng bộ, Redis Lua hold + optimistic lock `SeatStatus`, 1 bảng `payments` và Gateway composition.
