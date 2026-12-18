# Ôn tập Chương 5 + 6: Cài đặt, tích hợp và kiểm thử hệ thống

> Đối chiếu: `docs/Cinema Booking.docx` (16/12/2026) ↔ mã nguồn commit `ba5a8a4`. Hùng phụ trách chính các luồng xác thực, đặt vé, thanh toán, chat. Vũ phụ trách chính báo cáo Gateway, quản trị và kiểm thử đồng thời/hồi quy.
> Đây là chương hội đồng hay yêu cầu **mở mã** nhất. Mỗi luồng ở Mục 3 đều ghi tệp cần mở.

---

## PHẦN I. CHƯƠNG 5: CÀI ĐẶT VÀ TÍCH HỢP

### 1. Kiến trúc triển khai (Mục 5.1, Hình 5.1)

- **Client – Server + Microservices.** Frontend: React 19 + Vite 6 + Tailwind 4, được phục vụ bởi **Nginx** ở cổng 5173; Nginx chuyển các yêu cầu `/api` sang Gateway.
- **API Gateway :8080:** định tuyến, chặn `/internal/*`, gộp `/admin/reports`.
- **8 dịch vụ FastAPI**, mỗi dịch vụ có PostgreSQL riêng; Identity có `identity-redis`, AI có `ai-redis`, `ai-embedding`, `neo4j`.
- **Đồng bộ:** HTTP REST nội bộ + `X-Service-Key`. **Bất đồng bộ:** RabbitMQ 4.1 với `/cinema-public` và `/cinema-private`, kết hợp Outbox/Inbox.
- **Mỗi dịch vụ còn có tiến trình nền riêng:** `*-relay` (đọc Outbox rồi publish), `*-consumer`/`*-worker` (nhận sự kiện, chạy hết hạn ghế, suy luận cảm xúc, gửi email).

**Lý thuyết reverse proxy (Nginx):** nhận request từ trình duyệt rồi chuyển tiếp vào bên trong. Nhờ đó trình duyệt chỉ thấy một nguồn (origin), giảm vấn đề CORS và ẩn cấu trúc bên trong.

---

### 2. Tổ chức dự án (Mục 5.2, Bảng 5.1, 5.2)

**Monorepo:** một kho chứa toàn bộ mã.
- Ưu điểm: thay đổi xuyên dịch vụ nằm trong một commit, dùng chung CI và hợp đồng.
- Nhược điểm: kho lớn; phải tự giữ kỷ luật để các dịch vụ không import lẫn nhau.

| Thư mục | Vai trò |
|---|---|
| `apps/web/` | React/Vite (`components/`, `services/` (Axios), `hooks/`, `config/`, `utils/`) |
| `gateway/` | FastAPI Gateway; `app/aggregation.py` gộp báo cáo |
| `services/` | 8 dịch vụ, mỗi dịch vụ là một gói Python riêng (CSDL, Alembic, test riêng) |
| `packages/python-platform/` (`cinema_platform`) | Thư viện **kỹ thuật** dùng chung: `outbox.py`, `consume.py`, `broker.py`, `events.py` (envelope), `auth.py` (`X-Service-Key`). **Không** chứa nghiệp vụ hay ORM của dịch vụ nào |
| `contracts/` | Hợp đồng: `openapi/`, `events/v1/` (JSON Schema sự kiện), `internal/`, `payment/`… |
| `pipelines/` | Học máy ngoại tuyến (`ml/`), tri thức (`knowledge/`), cấu hình (`configs/`); tách khỏi image chạy API |
| `infra/`, `compose.yml` | Cấu hình RabbitMQ, compose kiểm thử cô lập, compose toàn hệ thống |
| `tests/`, `scripts/` | Kiểm thử hợp đồng, tích hợp; script tự động hóa |

**Khuôn mẫu bên trong một dịch vụ (`B737`):** `main.py` (khởi tạo app, vòng đời, middleware) · `config.py` (biến môi trường, Pydantic Settings) · `models/` (SQLModel) · `schemas/` (Pydantic vào/ra) · `router/` (endpoint công khai và nội bộ) · tầng nghiệp vụ · `alembic/`. **Không** import ORM của dịch vụ khác.

**Contract (hợp đồng giao tiếp):** OpenAPI cho REST, JSON Schema cho sự kiện, có đánh phiên bản `v1`. Nhờ có hợp đồng, một dịch vụ thay đổi bên trong mà không làm hỏng bên gọi; kiểm thử hợp đồng (`tests/contracts/`) phát hiện thay đổi phá vỡ tương thích.

---

### 3. Năm luồng nghiệp vụ trọng tâm (Mục 5.4), phải kể được từng bước

#### 3.1. Xác thực, xoay vòng phiên, RBAC (5.4.1; UC05, UC13; Hình A.9–A.11)
1. Gateway → Identity: kiểm tra rate limit trên `identity-redis` (cửa sổ 900 giây) → kiểm tra bcrypt.
2. Tạo dòng `login_sessions` (`sid`, `refresh_digest` = SHA-256 của refresh token, `expires_at`).
3. Cấp **access token** JWT HS256 (`kid`, `sub`, `sid`, sống 15 phút) và **refresh token** (cookie HttpOnly, path `/api/auth`, sống 7 ngày).
4. Các request sau: dịch vụ đích gọi `/internal/v1/auth/introspect` → `tokens.validate` kiểm tra chữ ký, **tra phiên** (`revoked_at`, hạn) → trả về `user_id`, vai trò, quyền.
5. Làm mới: refresh token cũ bị thay bằng token mới (**rotation**). Nếu token cũ bị dùng lại → thu hồi cả phiên (**phát hiện tái sử dụng**).
6. Đổi mật khẩu (`PUT /user/password`): thu hồi mọi phiên cũ, xoay phiên hiện tại. Đăng xuất hoặc bị khóa → thu hồi ngay.
- **Mở:** `identity-service/.../tokens.py` (validate dòng ~60), `sessions.py`, `rate_limit.py`, `router/api.py:219` (introspect).

#### 3.2. Giữ ghế bằng khóa hàng bi quan và tạo đơn (5.4.2; UC12 giai đoạn 1; Hình 2.14, A.8; Đoạn mã 5.1)
**Bước 1, giữ ghế** (`reservations.hold`, dòng 159):
1. Kiểm tra 1–20 ghế, không trùng.
2. `db.rollback()` → **đọc cấu hình suất từ Cinema qua HTTP trước khi khóa** (`sales.configuration`; chú thích ở `sales.py:33`).
3. `expire_show()` thu hồi hold và đơn quá hạn (giao dịch riêng, commit).
4. `SET LOCAL lock_timeout = '5s'`.
5. `lock_seats()`: `SELECT … FROM seat_status WHERE seat_id IN (…) ORDER BY seat_id FOR UPDATE`.
6. Tất cả ghế đều trống → HOLD + `hold_by_user_id`, `hold_token`, `hold_configuration_digest`, `hold_expired_at` (giờ CSDL + 600 giây) → **commit ngay**.
7. Có ghế đã bị giữ, hoặc chờ khóa quá 5 giây → **409** (`SEAT_LOCK_BUSY`), không giữ lẻ ghế nào. Thiếu bản ghi kho ghế → **503**.

**Bước 2, tạo đơn** (`bookings.py`, `checkout.py`):
1. Kiểm tra đúng chủ, đúng `hold_token`, hold còn hạn.
2. Đối chiếu giá hiện hành từ Cinema và Catalog → chụp giá vào đơn.
3. Ghi `bookings` (PENDING) + `tickets` + `booking_food_items` + cập nhật `seat_status` trong **một giao dịch**.
4. Chống trùng: `Idempotency-Key` (`uq_booking_user_idempotency`), mỗi `(user, showtime)` chỉ một đơn PENDING (`uq_pending_user_show_booking`), trigger giữ `hold_token` bất biến.
5. `booking-worker` thu hồi hold và đơn quá 600 giây → AVAILABLE / EXPIRED, phát `BookingExpired.v1`.

**Đoạn mã 5.1 `expire_show`, đọc hiểu được:** khóa các đơn PENDING quá hạn (`with_for_update`, theo `id`) → gom `seat_id` từ vé của các đơn đó và từ các hold quá hạn → **sắp xếp** → `lock_seats` một lần → đơn chuyển EXPIRED, thanh toán PENDING chuyển FAILED → `release_booking` → phát `BookingExpired.v1` → nhả các hold quá hạn còn lại. Thứ tự khóa vẫn là bookings trước, ghế sau.

**Lý thuyết cần nói được:**
- **Deadlock:** giao dịch A giữ X và chờ Y, giao dịch B giữ Y và chờ X. Cách tránh: **mọi luồng khóa theo cùng một thứ tự** (bookings theo `id` → `seat_status` theo `seat_id` → tickets). PostgreSQL tự phát hiện deadlock và hủy một bên, nhưng thiết kế tốt thì không để xảy ra.
- **Lost update:** hai giao dịch cùng đọc AVAILABLE rồi cùng ghi HOLD. `FOR UPDATE` buộc giao dịch thứ hai chờ và đọc lại giá trị mới.
- **Vì sao không gọi HTTP trong lúc giữ khóa:** gọi mạng chậm và có thể treo, khiến khóa bị giữ lâu và cả suất chiếu bị nghẽn.
- **Idempotency:** gọi một lần hay nhiều lần đều cho cùng kết quả. Client gửi lại (mạng chập chờn, bấm hai lần) không tạo hai đơn.
- **Advisory lock → row lock (ADR 0014, 15/12):** khóa theo suất chiếu bị thay bằng khóa từng dòng, để các ghế khác nhau xử lý song song và cơ chế chống trùng nằm ngay trong schema. Migration `booking 013_row_lock_concurrency.py`.

#### 3.3. Thanh toán VNPay theo Saga, Outbox/Inbox, phát hành vé (5.4.3; UC12 giai đoạn 2; Hình 2.15, 5.2; Đoạn mã 5.2)
1. **Khởi tạo:** Payment đọc checkout từ Booking theo `(booking_id, checkout_version)` → ghi `payments` → tạo URL VNPay ký HMAC-SHA512, `vnp_ExpireDate = min(hạn đơn, +10 phút)`.
2. **IPN:** kiểm tra chữ ký, mã tham chiếu, **số tiền** → **trong một giao dịch:** `payments.status = PAID`, `fulfillment_outcome = PENDING` + ghi `PaymentCaptured.v1` vào **Outbox**.
3. **payment-relay** đọc Outbox → publish lên `/cinema-public` kèm **publisher confirm**.
4. **booking-payment-consumer:** claim **Inbox** (`INSERT … ON CONFLICT DO NOTHING`; đã có thì bỏ qua) → khóa `bookings` rồi `seat_status` → đơn còn PENDING, còn hạn, khớp `hold_token` → HOLD → BOOKED (`version + 1`), đơn CONFIRMED, vé ISSUED → phát `PaymentBookingResult.v1` + `BookingConfirmationEmailRequested.v1`.
   - Đơn hết hạn hoặc `hold_token` không khớp → `REJECTED`, `reconciliation_status = OPEN` → quản trị viên đối soát (Hình 6.20).
5. **Notification:** nhận trên `/cinema-private` → `delivery_jobs` → dispatcher gửi SMTP STARTTLS (Mailpit khi chạy cục bộ), có thử lại, ghi `delivery_attempts`. **Gửi email lỗi không làm hủy vé.**
6. Thông điệp lỗi quá số lần thử → **DLQ**.

**Đoạn mã 5.2 `capture_event`:** tạo envelope với `event_id = uuid5(NAMESPACE_URL, "payment:{id}:PaymentCaptured.v1")` (**tất định**: cùng một thanh toán luôn cho cùng một id) → chỉ `enqueue` khi Outbox chưa có bản ghi đó. Nhờ vậy IPN gửi lặp không sinh sự kiện mới.

**Lý thuyết cần nói được:**
- **Dual write:** ghi CSDL rồi gửi broker là hai thao tác không nguyên tử; chết giữa chừng thì mất sự kiện hoặc gửi sự kiện cho dữ liệu chưa được lưu. Outbox biến việc này thành một giao dịch CSDL duy nhất.
- **Ngữ nghĩa giao nhận:** *at-most-once* (có thể mất), *at-least-once* (có thể lặp), *exactly-once* (khó đạt). Outbox cho at-least-once; Inbox + kiểm tra trạng thái biến việc **xử lý** trở nên lũy đẳng, nên kết quả tương đương exactly-once.
- **Saga:** không có 2PC (two-phase commit) giữa các dịch vụ, nên dùng chuỗi giao dịch cục bộ. Bước bù ở đây là ghi `REJECTED` và mở đối soát (**không** tự hoàn tiền).
  - **Choreography:** các dịch vụ phản ứng với sự kiện của nhau, không có bộ điều phối trung tâm. Luồng này gần với choreography.
  - **Orchestration:** có một bộ điều phối ra lệnh cho từng bước.
- **Ba lớp chống cấp vé trùng:** (1) Payment: PAID không lùi, `(provider, transaction_ref)` duy nhất, Outbox chỉ ghi một lần; (2) Inbox; (3) kiểm tra trạng thái đơn.
- **Mở:** `payment-service/.../service.py` (`capture_event`), `signatures.py`, `router/api.py:96`, `reconcile.py`; `booking-service/.../payment_consumer.py`, `payment_saga.py`; `packages/python-platform/src/cinema_platform/outbox.py`, `consume.py`.

#### 3.4. Báo cáo tổng hợp tại Gateway (5.4.4; UC07; Hình 2.16; Đoạn mã 5.3), phần của Vũ
1. **Kiểm tra quyền:** bearer token → Identity introspect → phải có `reports.view`; khoảng ngày ≤ 367, mã phim và mã rạp hợp lệ.
2. **Gọi song song bằng `asyncio.gather`**:
   - Đợt 1: Booking (doanh thu, số đơn, số vé, ghế đã bán), Cinema (tổng ghế mở bán, phòng, phim theo rạp), Review (tỷ lệ cảm xúc khi không lọc theo rạp).
   - Đợt 2: Review theo danh sách phim của rạp (khi có lọc rạp), Catalog theo lô ≤ 200 phim để lấy tên hiện hành.
3. **Gộp:** tính tỷ lệ lấp đầy, gắn `as_of`; Catalog lỗi thì dùng tên đã chụp trên đơn và `stale = true`.
4. **CSV:** UTF-8 **BOM** (để Excel đọc đúng tiếng Việt); tên phim bắt đầu bằng `= + - @ \t \r \n` thì thêm dấu `'` phía trước để **chống CSV/formula injection** (mở bằng Excel, công thức độc hại không chạy được).
- **Lý thuyết:**
  - `asyncio.gather` chạy nhiều coroutine cùng lúc, nên tổng thời gian ≈ thời gian của lời gọi chậm nhất thay vì cộng dồn.
  - **API Composition pattern:** gộp dữ liệu từ nhiều dịch vụ ở tầng trên.
  - Phương án khác: **CQRS** + read model được cập nhật bằng sự kiện.
  - Số liệu báo cáo chỉ **nhất quán cuối cùng**, không phải một ảnh chụp đồng thời của tất cả dịch vụ.
- **Mở:** `gateway/app/aggregation.py` (dòng 40 introspect, 119–125 gọi song song, 73 `_csv_response`).

#### 3.5. Hội thoại trợ lý AI (5.4.5; UC15; Hình 2.17, 2.18; Đoạn mã 5.4)
1. Gateway → AI Service (kèm phiên đăng nhập) → rate limit trên `ai-redis` → lưu tin nhắn vào `ai_db` → **phân luồng ý định**.
2. Câu hỏi tra cứu (phim, suất, giá, gợi ý) → `tool_agent` gọi công cụ đọc → `compose_reply` có hậu kiểm số liệu → trả thẻ suất + "Đặt trong chat".
3. Câu hỏi policy hoặc film_education → RAG `hybrid` + Neo4j → kiểm soát căn cứ → OpenAI Responses API.
4. **Đoạn mã 5.4:** lọc nguồn bằng `covers_specifics` (không còn nguồn nào → `decline`) → `support_spans` → đưa danh sách mã span vào `enum` của `source_id` trong JSON Schema.
- Chi tiết ở file ôn tập Chương 4.

---

### 4. CI và môi trường (Mục 5.5, Hình 5.3)

**CI (Continuous Integration):** mỗi lần push hoặc mở PR, GitHub Actions tự build và chạy test, phát hiện lỗi sớm. *CD (Continuous Delivery/Deployment)*: tự động phát hành; đồ án **chưa có** CD.

`.github/workflows/microservices-foundation.yml` gồm 3 job chạy trên `ubuntu-latest`:
1. **gateway:** `pytest gateway/tests`
2. **frontend:** `npm test`, `npm run lint`, `npm run build`
3. **regression:** `compose.migration-tests.yml` chạy hồi quy các dịch vụ, kiểm tra hợp đồng và schema, smoke test `review-inference-smoke`

**Phần cứng:** Windows 11, AMD Ryzen AI 9 HX 370, RAM 31,1 GiB; Docker Desktop VM 24 CPU logic, 15,2 GiB. GPU huấn luyện (Chương 3): RTX 5060 Laptop 8 GiB.

**Công cụ:** VS Code, Git, GitHub Actions; PostgreSQL 15, Redis 7, RabbitMQ 4.1; FastAPI, SQLModel, Alembic, React 19, Vite 6, Tailwind 4, Axios, Nginx, Pytest, Playwright; Docker, Compose, OpenAI Responses API, VNPay Sandbox, Mailpit.

---

## PHẦN II. CHƯƠNG 6: KẾT QUẢ VÀ KIỂM THỬ

### 5. Giao diện (Mục 6.1–6.2): biết hình nào minh họa chức năng nào

| Phân hệ | Hình | Chức năng | UC |
|---|---|---|---|
| Khách | 6.1, 6.2 | Đăng nhập, đăng ký | UC13 |
| Khách | 6.3–6.7 | Đặt vé 5 bước: danh sách phim → chọn ghế (giữ 600 giây, có đếm ngược) → combo → xác nhận + VNPay → vé QR | UC11, UC12, UC14 |
| Khách | 6.8 | Đánh giá phim (chỉ người đã mua vé) | UC16 |
| Khách | 6.9 | Chatbot: RAG có nguồn, tra suất, thẻ suất, "Đặt trong chat" | UC15 |
| Khách | 6.10 | Hồ sơ, đổi mật khẩu (thu hồi phiên khác), lịch sử đơn, vé | UC13, UC14 |
| Quản trị | 6.11, 6.12 | Phim; phòng chiếu và sơ đồ ghế (kiểm tra xung đột với Booking) | UC01, UC02, UC04 |
| Quản trị | 6.13, 6.14 | Suất chiếu, kiểm tra trùng khung giờ | UC03 |
| Quản trị | 6.15, 6.16 | Nhân viên, khóa/mở tài khoản, RBAC | UC05 |
| Quản trị | 6.17 | Kiểm duyệt nhận xét + nhãn cảm xúc + "Điểm mô hình" (`scores[label] × 100%`) + phiên bản mô hình; nhãn = argmax, không có quy tắc ghi đè | UC08 |
| Quản trị | 6.18 | Tài liệu RAG: tải lên, thử truy xuất, phê duyệt | UC06 |
| Quản trị | 6.19, 6.20 | Báo cáo + CSV; đối soát thanh toán (OPEN → RESOLVED) | UC07 |

---

### 6. Kiểm thử (Mục 6.3, Bảng 6.1, Phụ lục B)

**Lý thuyết các loại kiểm thử, phân biệt được:**
| Loại | Kiểm tra gì | Trong đồ án |
|---|---|---|
| Unit | Một hàm hoặc component, cô lập | 42 ca frontend; phần lớn test trong từng dịch vụ |
| Integration | Nhiều thành phần chạy thật với nhau (CSDL, broker) | `tests/integration/`, các test chạy trên PostgreSQL và RabbitMQ thật |
| Contract | Hợp đồng API và sự kiện không bị phá vỡ | `tests/contracts/`, `contracts/` |
| Regression | Chạy lại toàn bộ để chắc thay đổi mới không làm hỏng cái cũ | `service-tests`, 885 ca |
| Smoke | Kiểm tra nhanh hệ thống có "sống" không | `review-inference-smoke` |
| Concurrency | Nhiều luồng chạm cùng tài nguyên | `test_row_lock_concurrency.py` (`Barrier(2)`), `test_pessimistic_*` |
| E2E | Toàn luồng qua trình duyệt | Playwright (`chat-clock-flow.mjs` 5/5); chưa có dòng riêng trong Bảng 6.1 |
| Load | Hiệu năng khi tải cao | **Chưa có** |

**Bảng 6.1 (đợt 04/12/2026, commit `453f3fe`):**
| Bộ | Lệnh | Kết quả |
|---|---|---|
| Gateway | `python -m pytest gateway/tests -q` | 103/103 (1,26 giây) |
| Frontend | `npm test; npm run lint; npm run build` (Node 22) | 42/42 + ESLint + build |
| Hồi quy 8 dịch vụ | `docker compose -p cinema-migration-tests -f infra/compose/compose.migration-tests.yml run --build --rm service-tests` | **885/885**, 0 lỗi, 0 bỏ qua, 6 subtests (376,67 giây) |

**Kịch bản O2 (`B870`–`B873`), nhớ tên và ý nghĩa:**
| Kiểm thử | Chứng minh |
|---|---|
| `test_only_one_user_can_hold_a_seat` | Tranh chấp một ghế: chỉ một người giữ được |
| `test_conflicting_group_does_not_partially_hold` | Nhóm ghế xung đột: 409, không giữ lẻ ghế nào |
| `test_wrong_token_and_new_checkout_without_token_are_rejected` | Tạo đơn bắt buộc đúng `hold_token` |
| `test_payment_and_replay_are_atomic_without_cinema` | Callback lặp không tạo đơn hay vé trùng |
| `test_missing_inventory_is_not_inferred_or_inserted` | Thiếu kho ghế thì từ chối, không tự đoán AVAILABLE |
| `test_late_capture_cannot_take_reallocated_seat` | Thanh toán muộn không chiếm được ghế đã cấp cho người khác → đối soát |
| `test_payment_capture_waits_for_show_expiry`, `test_release_waits_for_showtime_lock` | Tuần tự hóa giữa hết hạn, nhả ghế và thanh toán |

**Phụ lục B (Bảng B.1):** ánh xạ UC01–UC16 với nhóm test và số ca (ví dụ UC12 có 104 ca, UC15 có 255 ca nhưng là `react_lookup` ở `453f3fe`, **chưa** bao gồm `tool_agent`).

⚠️ **Điểm yếu lớn nhất của chương:** mọi con số kiểm thử thuộc đợt 04/12. Sau đó mã đã đổi: `tool_agent` (05/12), khóa dòng ADR 0014 + `test_row_lock_concurrency.py` (15/12), pgvector/hybrid (16/12), điều kiện đã mua vé, các bản sửa AI (17/12). Nên chạy lại trước Chủ nhật. Xem file phản biện, mục A1 và H1.

---

### 7. Kết luận (phần Kết luận của quyển, Bảng K.1): đối chiếu mục tiêu

| Mục tiêu | Căn cứ đã đạt | Còn hở |
|---|---|---|
| O1 | 8 dịch vụ + Gateway + web, 16 UC, 885/103/42 | Số kiểm thử thuộc bản cũ |
| O2 | Khóa bi quan + `hold_token`, Saga Outbox/Inbox, test tranh chấp, IPN lặp, thanh toán muộn | Test chạy trên cơ chế advisory cũ; chưa thử tải |
| O3 | `/admin/reports`, CSV chống injection, `reports.view`, `stale` | Nhất quán cuối cùng |
| O4 | 24 lượt, ViSoBERT dẫn đầu bộ công khai, pilot phim | Miền phim chưa phân định được; ngưỡng 0,65 chọn tay |
| O5 | RAG hybrid + Neo4j, kiểm soát căn cứ, đặt vé có xác nhận; 24/24, 8/8 policy, 3/8 điện ảnh, 7/8 từ chối | Chưa chấm tay; Neo4j chưa đóng góp; tool loop chưa đo |

**Hạn chế:** một seed, dữ liệu phim nhỏ; truy xuất xuyên ngôn ngữ còn kém, chưa chấm tay; chỉ chạy cục bộ và Sandbox, chưa thử tải.
**Hướng phát triển:** gán nhãn bởi nhiều người + đo độ đồng thuận; chỉnh ngưỡng vector, tập gold độc lập, chấm tay; Kubernetes đa nút + giám sát + thử tải.

---

## 8. Câu hỏi tự kiểm tra

1. Kể từng bước luồng giữ ghế; tại bước nào lời gọi HTTP xảy ra, và vì sao lại ở đó?
2. Deadlock là gì? Đồ án tránh bằng cách nào? `lock_timeout` để làm gì?
3. Dual write là gì? Outbox giải quyết thế nào? Vì sao `event_id` dùng `uuid5`?
4. At-least-once khác exactly-once thế nào? Đồ án đạt được loại nào và bằng cách nào?
5. Saga ở đây là choreography hay orchestration? Bước bù là gì?
6. Thanh toán muộn thì hệ thống làm gì? Test nào chứng minh?
7. Access token bị thu hồi ngay khi đăng xuất bằng cơ chế nào?
8. `asyncio.gather` giúp gì? CSV injection là gì? Vì sao cần BOM?
9. Unit, integration, contract, regression, smoke, E2E, load khác nhau thế nào? Đồ án thiếu loại nào?
10. 885/885 chạy ngày nào, trên commit nào? Bản demo đã được kiểm thử chưa?
11. Monorepo có ưu và nhược điểm gì? `packages/python-platform` được phép chứa gì?

→ Câu hỏi phản biện liên quan: `docs/phan-bien-2026-12-20.md`, mục D, H.
