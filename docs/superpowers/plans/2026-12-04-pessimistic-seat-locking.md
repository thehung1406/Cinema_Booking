# Pessimistic Seat Locking Implementation Plan

**Trạng thái thực thi:** Người dùng đã duyệt và yêu cầu triển khai ngày 04/12/2026. Code của Tasks 1–7 đã được thực hiện trên nhánh `codex/pessimistic-seat-locking`; xem kết quả kiểm tra và giới hạn tại `docs/reports/2026-12-04-pessimistic-seat-locking.md`. Checklist bên dưới lưu trình tự kế hoạch ban đầu; không phải biên bản triển khai database đang phục vụ. Cutover và rehearsal trên bản restore vẫn là điều kiện triển khai riêng.

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Chuyển toàn bộ giữ/nhả/xác nhận ghế về PostgreSQL pessimistic locking, có đủ seat_status trước khi suất được mở bán và không có fallback thiếu row = AVAILABLE.

**Architecture:** Cinema tiếp tục sở hữu cấu hình, Booking sở hữu trạng thái ghế và đơn. Khóa dòng trong transaction ngắn; HOLD + token + deadline lưu quyền giữ tối đa 600 giây. Cinema sync inventory qua API nội bộ trước khi mở bán; worker hiện có thu hồi hold/booking hết hạn.

**Tech Stack:** Python 3.11+, FastAPI, SQLModel/SQLAlchemy, PostgreSQL, Alembic, React/Vite, RabbitMQ outbox hiện có; không thêm dependency.

**Spec:** `docs/superpowers/specs/2026-12-04-pessimistic-seat-locking-design.md` (đã được duyệt để thực hiện).

## Global Constraints

- Giai đoạn lập kế hoạch đã kết thúc sau khi người dùng duyệt. Thực hiện code và kiểm tra cô lập; chưa chạy migration hoặc đổi runtime đang phục vụ.
- Transaction ngắn, không giữ connection/lock trong 10 phút hoặc qua HTTP dependency của Booking.
- Bắt buộc row cho mỗi `(showtime_id, seat_id)`; runtime read/hold/checkout/payment không tự INSERT.
- Giữ bốn bảng nghiệp vụ, immutable checkout facts, BOOKED, vé và payment result; không sửa migration đã phát hành.
- Deadline tối đa 600 giây từ lúc giữ đầu tiên; không gia hạn khi thêm ghế, retry hoặc checkout.
- Thứ tự khóa: idempotency/payment → showtime 7810 → booking ID → seat_id → vé/outbox. Khóa chờ 5 giây, rollback và HTTP 409/code SEAT_LOCK_BUSY khi timeout/deadlock; consumer giữ retry DBAPIError.
- Giữ advisory lock theo suất do các trigger hiện có phụ thuộc; chưa tối ưu song song cùng suất trong đợt này.
- Phát hành đồng bộ contract token mới; token chỉ hiển thị cho owner. Legacy payload thiếu token chỉ được replay với explicit key + booking.hold_token NULL + legacy hash khớp. Redis Identity/AI không thuộc phạm vi gỡ.
- Workspace hiện có thay đổi chưa commit ở web/chat/AI/docs; chỉ sửa phần cần cho API mới, không reset hoặc ghi đè công việc đó.

## Review Focus

- Mất ACK sau Booking seed nhưng trước Cinema OPEN: CLOSED khôi phục bằng OPEN retry hoặc sync-only cho past/0 ghế, không tạo trùng suất (Task 5).
- Request nhả/checkout cũ cùng user đến sau lượt giữ mới: token cũ không tác động lượt mới (Tasks 3, 4, 6).
- Hold chưa có booking hết hạn khi worker ngừng: API đọc/hold thu hồi được, không chờ cron (Task 3).
- Lock wait đi qua deadline, hoặc chỉnh Cinema cùng lúc giữ ghế: kiểm tra giờ sau khóa và hai thứ tự race (Tasks 3, 5).
- Backfill gặp BOOKED ngoài cấu hình hoặc source không bao gồm CLOSED/past: báo lỗi rõ, không mất dữ liệu và không mở ghi (Task 7).

## File map

- Schema/model: `services/booking-service/alembic/versions/012_pessimistic_seat_holds.py`, `models/seat_status.py`, `models/booking.py`.
- Inventory và CLI mới: `services/booking-service/src/booking_service/seat_inventory.py`; route nội bộ trong `router/internal.py`. Inventory chỉ INSERT missing; không xóa/ghi đè row cũ để tránh stale sync.
- Nghiệp vụ: `reservations.py`, `bookings.py`, `payment_saga.py`, `sales.py`, `worker.py`, `main.py`, `config.py`, `schemas/seat.py`, `schemas/booking.py` trong Booking.
- Cinema lifecycle: `services/cinema-service/src/cinema_service/service.py`, `clients.py`, `router/api.py`; tái dùng SalesRead, không tạo bảng đồng bộ mới.
- Caller: `apps/web/src/components/{SeatSelection,FoodSelection,ChatBooking,AIAssistant}.jsx`, `apps/web/src/services/chatBooking.js`, `services/ai-service/src/ai_service/{booking_tools,chat}.py` và schema checkout/caller nếu được import tại các file đó.
- Contract/deploy/docs: `contracts/openapi/booking.v1.json`, `contracts/internal/{booking,cinema-sales}.v1.md`, `compose.yml`, `infra/compose/compose.migration-tests.yml`, Booking README/runbook và ADR mới.

## Task 1: Schema giữ ghế bền vững và constraint

**Files:** Create migration `services/booking-service/alembic/versions/012_pessimistic_seat_holds.py` (revision booking_012, down_revision booking_011); modify `services/booking-service/src/booking_service/models/{seat_status,booking}.py`; create `services/booking-service/tests/test_pessimistic_seat_schema.py`.

**Interfaces:** SeatStatus bổ sung `hold_by_user_id: int | None`, `hold_token: str | None` (UUID chuỗi 36), `hold_expired_at: datetime | None`, `hold_configuration_digest: str | None` (64), `hold_attempt_id: str | None` (UUID chuỗi 36). Booking bổ sung `hold_token: str | None`. Không xóa version, không đổi API model lịch sử.

- [ ] Viết tests: HOLD thiếu bốn metadata chính bị constraint từ chối; marker optional chỉ tồn tại trên HOLD; AVAILABLE/BOOKED có metadata bị từ chối; token booking không sửa được sau insert; BOOKED không nhả/xóa; giữ unique cặp suất/ghế. Upgrade từ booking_011 bảo toàn BOOKED/version/checkout digest/outbox, từ chối nguồn còn PENDING chưa drain.
- [ ] Chạy `python -m pytest services/booking-service/tests/test_pessimistic_seat_schema.py -q` trong isolated PostgreSQL; xác nhận fail vì schema mới chưa tồn tại.
- [ ] Thêm trạng thái HOLD, cột, constraint/index và mở rộng guard immutable cho booking.hold_token. UNAVAILABLE tiếp tục là response theo khả năng bán từ Cinema, không lưu thành booking state. Không bắt historical confirmed/expired booking có token; mới PENDING bắt buộc token. Giữ các guard chống bán/vé trùng.
- [ ] Chạy lại file test, xác nhận pass. Thay đổi fixture chỉ để chuẩn bị token hợp lệ cho booking mới trong test schema.
- [ ] Commit riêng schema/model/tests khi thực thi; các task commit không phải đợt deploy độc lập.

## Task 2: Inventory rõ ràng và API đồng bộ nội bộ

**Files:** Create `services/booking-service/src/booking_service/seat_inventory.py`; modify `services/booking-service/src/booking_service/router/internal.py`; create `services/booking-service/tests/test_seat_inventory.py`; update `contracts/internal/cinema-sales.v1.md`.

**Interfaces:**
- `inventory_digest(config: SalesRead) -> str`: dùng config.digest() hiện có cho ACK; không lưu thêm bảng config.
- `InventoryNotReadyError(RuntimeError)`: lỗi miền khi thiếu row; HTTP map 503, payment consumer map RetryableEventError, không dùng HTTPException trong helper chung.
- `sync_inventory(db: Session, config: SalesRead) -> dict`: helper không commit/HTTP; khóa suất rồi INSERT missing pair ON CONFLICT DO NOTHING, tuyệt đối không UPDATE/DELETE; return `{showtime_id, seat_count, configuration_digest}` xác nhận đủ row cho payload.
- `require_inventory(db: Session, config: SalesRead, *, for_update: bool = False) -> list[SeatStatus]`: đủ row cho tập ID dự kiến; thiếu row raise InventoryNotReadyError; bỏ qua row dư không thuộc cấu hình, không tự xóa.
- PUT `/internal/v1/sales/{showtime_id}/seat-inventory`: allow Cinema/operator, validate SalesRead + path ID, gọi sync và commit.

- [ ] Tests: sync ACTIVE/INACTIVE tạo đủ AVAILABLE; replay không reset HOLD/BOOKED/metadata; path mismatch 422; caller lạ 403; require_inventory thiếu row raise domain error mà row count không đổi. Request sync A cũ bị delay, B seed cấu hình mới rồi A tiếp tục: A chỉ thêm row dư, không xóa/reset row của B. Zero-seat payload trả ACK 0 và không xóa row cũ.
- [ ] Chạy `python -m pytest services/booking-service/tests/test_seat_inventory.py -q`, xác nhận fail trước implementation.
- [ ] Implement initializer additive-only, khóa suất, không gọi Cinema, không ghi lại row hiện hữu. Physical ACTIVE/INACTIVE được validate từ SalesRead tại runtime. HTTP adapter map domain error thành 503.
- [ ] Chạy lại tests, xác nhận ACK count/digest và dữ liệu row sau mỗi retry; commit task.

## Task 3: Giữ/đọc/nhả/expiry bằng pessimistic locking

**Files:** Modify `services/booking-service/src/booking_service/{reservations,sales,worker,options,facts,main}.py`, `schemas/seat.py`, `router/seat.py`, `router/internal.py`; create `services/booking-service/tests/test_pessimistic_holds.py`; update `services/booking-service/tests/{booking_support,test_booking,test_four_table_runtime,test_payment_expiry_locking}.py`.

**Interfaces:**
- `db_now(db: Session) -> datetime`: đọc clock_timestamp() sau khi lấy khóa.
- `lock_seats(db: Session, show_id: int, seat_ids: list[int]) -> list[SeatStatus]`: FOR UPDATE/populate_existing/order_by seat_id; thiếu row raise InventoryNotReadyError, không insert.
- `verify_user_holds(db: Session, show_id: int, user_id: int, seat_ids: list[int], configuration_digest: str | None, *, hold_token: str, expected_expires_at: datetime | None = None, require_exact_set: bool = True) -> datetime | None`.
- `hold(...)`/`release(...)` giữ URL/signature nghiệp vụ hiện tại, thêm `hold_token` cho release. `expire_show(db, show_id) -> int` tiếp tục trả số booking expired, đồng thời nhả HOLD hết hạn. Helper không commit; endpoint/tick commit.
- `finalize_hold(db: Session, show_id: int, user_id: int, hold_token: str, attempt_id: str, requested_ids: list[int], added_ids: list[int], *, accepted: bool, require_exact_selection: bool, show_starts_at: datetime) -> bool`: sau Cinema reread, khóa lại suất/row; validate mọi requested_id, exact set, giờ bắt đầu/deadline sau khóa, owner/token và không marker khác; chỉ clear marker của attempt hiện tại. added_ids chỉ dùng giới hạn compensation đúng token/attempt, không release PENDING/BOOKED. Caller commit, không HTTP dưới khóa.
- `count_live_holds(db: Session, show_id: int) -> int`; state Booking chỉ truy vấn DB.
- `worker.tick(engine) -> int`: tìm suất có expired booking hoặc expired hold, tối đa 100 suất/tick, không cần Redis.

- [ ] Tests PostgreSQL hai connection thật: cùng ghế chỉ một user thành công; một ghế trong nhóm lỗi rollback các ghế vừa đổi; cùng user thêm ghế vẫn token/deadline cũ; max 20 cho cả nhóm; exact selection mismatch 409; inactive/BOOKED không giữ được.
- [ ] Tests: availability/count thiếu row 503; ghế vật lý INACTIVE trả UNAVAILABLE dù booking state AVAILABLE; token chỉ xuất hiện cho owner; release token cũ trả 0, không nhả token mới; expiry không cần booking; worker tắt vẫn thu hồi khi đọc/hold; pending checkout chặn release; lock wait vượt deadline không xác nhận hold/payment cũ.
- [ ] Tests: pause sau reserve commit, availability không cung cấp checkout token hợp lệ cho provisional group; checkout bị chặn tới finalize; compensation A không nhả ghế đã release/re-add bởi attempt B dù cùng group token. A đang reread thì một requested seat đã giữ trước bị release: A không trả success; no-added retry khi nhóm có marker khác và hai request thêm đồng thời trả SEAT_LOCK_BUSY. Internal options/facts nhiều suất không giữ write transaction qua next Cinema HTTP; writes_enabled=False không cho GET/tool chạy cleanup.
- [ ] Chạy `python -m pytest services/booking-service/tests/test_pessimistic_holds.py -q`, xác nhận fail vì vẫn dùng Redis/thiếu row lock.
- [ ] Thay Lua bằng reserve→reread→finalize: reject SEAT_LOCK_BUSY nếu nhóm còn marker khác; row mới thêm mang hold_attempt_id, chưa checkout được; commit, re-read Cinema ngoài lock; final transaction kiểm mọi requested ID, exact set, giờ bắt đầu/deadline, token/attempt và clear marker hoặc bù đúng added IDs/token/attempt. Không tăng deadline nhóm. Reuse advisory lock 7810, lock_timeout 5s; serialize booking trước seat row. Lỗi một ghế rollback cả nhóm.
- [ ] Implement availability từ explicit rows; expiry/cancel vé/event có cùng transaction, commit từng suất trước next remote read; frozen mode không ghi qua GET/tool. Worker hiện có quét cả hold không booking. Không thêm scheduler. HTTP map lock timeout/deadlock 409 với detail `{code:'SEAT_LOCK_BUSY',message:'Ghế đang được xử lý. Vui lòng thử lại.'}` sau rollback; consumer không dùng HTTP mapping này.
- [ ] Đổi fixture mặc định sang PostgreSQL-only và seed inventory rõ ràng qua Task 2; historical migration tests vẫn dùng schema/fixture đúng revision cũ. Viết test chứng minh không có lệnh Redis trong read/hold/expiry/state.
- [ ] Chạy lại file mới cùng test expiry liên quan, xác nhận pass; commit task.

## Task 4: Checkout, payment, cancel cùng token và transaction

**Files:** Modify `services/booking-service/src/booking_service/{bookings,payment_saga,reservations,checkout}.py`, `schemas/booking.py`, `booking_repo.py` nếu cần thứ tự khóa; update tests `test_booking.py`, `test_booking_cancellation.py`, `test_checkout_prefetch.py`, `test_four_table_runtime.py`, `test_payment_expiry_locking.py`.

**Interfaces:**
- BookingCreateRequest thêm `holdToken: str | None = None`, validate UUID nếu có. Nghiệp vụ tạo mới bắt buộc token; optional schema chỉ cho legacy replay explicit key. Request_hash mới gồm token, hash legacy chỉ dùng để so bản ghi cũ hold_token NULL.
- `book_seats_pessimistic(db: Session, booking: Booking, seat_ids: list[int]) -> bool`: kiểm tra tất cả ticket-seat row/token/user/deadline/marker rồi chuyển cả nhóm, không commit/INSERT. False cho business conflict, InventoryNotReadyError cho missing row. Thay toàn bộ caller book_seats_optimistic; consumer map missing row thành RetryableEventError, giữ DBAPIError cho retry deadlock/timeout hiện có.
- `release_booking(db, booking, ...)` nhả row đúng token trong transaction của caller, không callback after_commit.

- [ ] Tests: checkout sai token/tập ghế hoặc token đã hết hạn 409; group còn attempt marker không checkout được; không gia hạn deadline; missing row HTTP 503/consumer retry không insert và không ghi REJECTED vĩnh viễn; retry cùng key/body trả response cũ sau CONFIRMED/EXPIRED dù dependency ngừng; key dùng cho token khác conflict. New request không token 422; legacy booking NULL token replay được bằng explicit key/hash cũ; legacy no-key/no-token không tạo đơn mới. Parametrize key có/không: new no-key derive `hold:{show}:{token}` trước dependency.
- [ ] Tests: payment-vs-expiry/cancel ở cả hai thứ tự; một seat sai token không BOOKED một phần; callback cũ không lấy ghế token mới; callback lặp và payment ID thứ hai không cấp thêm vé; cancel terminal nhả ngay; database rollback giữ nguyên booking/hold/ticket/outbox trước transaction.
- [ ] Chạy các test mới/đổi bằng `python -m pytest services/booking-service/tests/test_booking_cancellation.py services/booking-service/tests/test_payment_expiry_locking.py services/booking-service/tests/test_checkout_prefetch.py services/booking-service/tests/test_four_table_runtime.py -q`, xác nhận red.
- [ ] Thay _require_redis_holds bằng verify DB có session/token; lưu token lên booking; derive implicit key từ token trước dependency; giữ explicit legacy replay/hash và post-cutover replay trước dependency. Prefetch ngoài write locks; không sửa facts/digest lịch sử hoặc payment result. Lấy giờ sau khóa. Không đổi chính sách callback đến sau hạn.
- [ ] Chuyển thanh toán thành HOLD→BOOKED trong cùng transaction xác nhận đơn/phát vé/outbox; terminal cancel/expiry nhả đúng token cùng transaction. Bỏ Redis release-after-commit và optimistic helper khi không còn caller.
- [ ] Chạy lại Booking regression, xác nhận pass; commit task.

## Task 5: Tạo/sửa suất quản trị luôn bảo đảm inventory

**Files:** Modify `services/cinema-service/src/cinema_service/{service,clients,migrate}.py`, `router/api.py`; create `services/cinema-service/tests/test_showtime_seat_inventory.py`; update tests `test_cinema_protocol.py`, `test_live_sales_mutations.py`, `test_live_hold_races.py`, `test_booking_sales_recovery.py`, `test_room_sales_close.py`, `test_price_deadline.py`, `test_cinema_transfer.py`; modify `apps/web/src/components/admin/AdminCatalogPages.jsx` cho thông báo/recovery.

**Interfaces:**
- `Clients.sync_seat_inventory(config: SalesRead) -> dict`: gọi PUT Task 2, kiểm ACK ID/count/digest; không gọi reverse read.
- `sync_showtime_inventory(db, clients, show: Showtime) -> None` trong Cinema service: tạo SalesRead payload dưới room lock hiện có và kiểm ACK, không ghi DB Booking trực tiếp.
- `service.mutate()` giữ signature public, bổ sung CLOSED→sync→OPEN cho create/open và thay đổi membership.
- `repair_seat_inventory(engine, clients, showtime_id: int) -> dict`: dưới room lock hiện có, snapshot và sync additive-only; không đổi sales_state. POST `/admin/showtimes/{id}/seat-inventory/sync`, permission showtimes.manage + writes guard, dùng hàm này; hỗ trợ past/CLOSED/zero-seat. Return ACK + sales_state; sync failure nhiều suất có `affected_showtime_ids` trong detail.
- GET `/internal/v1/seat-inventories` allow operator: `after_id: int = 0`, `limit: int = 200` (1..200), return `{items: list[SalesRead], next_after_id: int | None, has_more: bool}`; bao gồm CLOSED/past chưa soft-delete. Route static, không shadow dynamic sales route.

- [ ] Tests: create thành công có đầy đủ row trước OPEN; Booking không sẵn sàng/timeout/mất ACK để suất CLOSED với lỗi `detail:{code:'SEAT_INVENTORY_NOT_READY',message:...,showtime_id:id}`; OPEN retry seed idempotent và mở đúng một suất; create chưa có ghế vẫn seed 0 và CLOSED.
- [ ] Tests: thêm ghế và chuyển phòng đảm bảo đủ row cho tất cả inventory liên quan; sync một suất lỗi giữ toàn bộ affected shows CLOSED, lỗi trả affected_showtime_ids; xóa/INACTIVE ghế không reset/xóa row và API dùng cấu hình hiện hành để ngừng bán; không xóa BOOKED. Sync-only repair past/CLOSED/zero-seat không OPEN; OPEN repair suất đủ điều kiện. Bootstrap không mở suất khi inventory chưa seed. CLOSED/past có trong inventory listing, deleted không có, pagination không bỏ/trùng ID.
- [ ] Tests race hai thứ tự bằng PostgreSQL thật: hold-vs-edit, hold-vs-close/sync, ACK trước/sau Cinema commit; request config đọc cũ bị bù đúng token, hold cũ của user không bị mất; không deadlock HTTP khi Cinema giữ room lock.
- [ ] Chạy `python -m pytest services/cinema-service/tests/test_showtime_seat_inventory.py services/cinema-service/tests/test_live_hold_races.py -q`, xác nhận red.
- [ ] Implement lifecycle theo spec; giữ session room lock qua commit và release finally; sync không reverse-call Cinema. Giữ guard historical references và deadline budget cho price routes; không thêm sync cho price-only change không cần thiết.
- [ ] Update API và UI quản trị: lỗi SEAT_INVENTORY_NOT_READY nghĩa là suất/cấu hình đã lưu CLOSED; reload, đóng form create đã lưu và thông báo ID/affected IDs; cung cấp Đồng bộ ghế cho sync-only và Mở bán cho suất đủ điều kiện, không tự POST lại create hoặc mở suất đã đóng chủ đích. Chạy Cinema regression và commit task.

## Task 6: Contract và caller web/AI cùng mã lượt giữ

**Files:** Modify `contracts/openapi/booking.v1.json`, `contracts/internal/{booking,cinema-sales}.v1.md`; web files trong File map và `apps/web/src/components/FoodSelection.jsx`; AI `booking_tools.py`, `chat.py` và caller/schema thực tế tìm bằng rg; tests `apps/web/tests/{chat-booking.test,chat-booking-flow,chat-seat-map-flow,food-flow,admin-flow}.mjs`, `services/ai-service/tests/test_chat_booking.py`, `tests/contracts/test_web_contracts.py`, `tests/integration/test_gateway_services.py`, `services/payment-service/tests/test_saga.py`.

**Interfaces:** Public API như bảng trong spec; hold responses/owner availability cung cấp `hold_token`; release/cancel nhận `hold_token`; checkout nhận `holdToken`. AI tool schema dùng `hold_token` rồi mapping sang holdToken ở BookingTools.checkout. Giữ token trong server-confirmed draft, không suy ra từ text LLM.

- [ ] Tests: chọn ghế→thêm đồ ăn→checkout truyền đúng token; thêm ghế không đổi countdown; reload khôi phục token owner; release cũ không nhả hold mới; checkout retry dùng nguyên payload/token/key sau network timeout hoặc 409 SEAT_LOCK_BUSY, không xóa stored attempt vì mọi 409. AI BookingTools phải giữ mã lỗi cho caller quyết định retry. Chat và UI thường đều có coverage; gateway/payment saga test tạo đơn truyền token thật từ hold.
- [ ] Chạy `npm --prefix apps/web test` và `python -m pytest services/ai-service/tests/test_chat_booking.py tests/contracts -q`, xác nhận những test contract mới fail trước sửa caller.
- [ ] Propagate token qua seat objects/navigation/chat draft/session scope và request payload; cập nhật mock API/strict model validators. Bảo toàn machine-readable detail.code qua AI BookingTools, normalize detail.message cho UI; riêng SEAT_LOCK_BUSY giữ nguyên pending attempt/key/body. Không thay layout/copy ngoài lỗi cần giải thích. Giữ và tích hợp các sửa web/chat/AI đang có trong workspace.
- [ ] Update OpenAPI + internal contract, kiểm token không xuất hiện cho user khác. Chạy lại tests; commit task.

## Task 7: Backfill, gỡ Redis riêng Booking và rollout

**Files:** Extend `services/booking-service/src/booking_service/seat_inventory.py` với CLI; modify `main.py`, `config.py`, `pyproject.toml`, `services/booking-service/tests/booking_support.py`, `services/booking-service/src/booking_service/migrate.py`, `services/booking-service/tests/test_booking_transfer.py`, `compose.yml`, `infra/compose/compose.migration-tests.yml`; create `services/booking-service/tests/test_seat_inventory_backfill.py`, `docs/runbooks/pessimistic-seat-locking.md`, `docs/adr/0013-pessimistic-seat-locking.md`; update Booking README và tài liệu cơ chế chống trùng ghế hiện có.

**Interfaces:** `backfill(engine, cinema_client, *, apply: bool = False, frozen: bool = False) -> dict` và `python -m booking_service.seat_inventory --dry-run` / `--apply --frozen`. Chỉ seed/sync chủ đích qua Task 2, không trong Alembic schema migration. Operator credential từ environment, không ghi secret ra manifest.

- [ ] Tests: listing bao gồm CLOSED/past; dry-run không ghi; apply thiếu frozen hoặc source/destination writes_enabled=True bị từ chối; live hold/PENDING bị từ chối; BOOKED ngoài cấu hình báo lỗi; backfill hai lần không trùng; digest/facts/accepted payments/vé/outbox không đổi. Offline transfer giữ đủ cột hold mới và yêu cầu nguồn/đích không còn HOLD hiệu lực/PENDING.
- [ ] Chạy `python -m pytest services/booking-service/tests/test_seat_inventory_backfill.py services/booking-service/tests/test_booking_transfer.py -q`, xác nhận red.
- [ ] Implement manifest kiểm kê và CLI, giữ rows lịch sử không thuộc suất còn sống. Readiness kiểm schema giữ ghế mới và PostgreSQL, không ping Redis. Bỏ redis dependency/config/env/depend_on riêng Booking/payment-consumer nếu dùng chung cấu hình; giữ Redis test cho AI/Identity và legacy migration adapter cần nó.
- [ ] Compose bỏ booking-redis khỏi runtime mới nhưng không xóa volume/container lịch sử bằng lệnh destructive; reuse booking-worker. Test fixture mặc định không skip vì thiếu BOOKING_REDIS_URL. Cập nhật những scaffold/audit/smoke scripts thực sự còn tham chiếu bằng rg.
- [ ] Runbook ghi cutover có drain như spec, thứ tự backup/schema/backfill/verify/start/smoke/open; dừng khi manifest lệch. Sau schema thay đổi, rollback bằng backup có đối soát payment; không cho binary cũ ghi schema mới.
- [ ] Chạy tests task và smoke Booking không có booking-redis; commit task.

## Kiểm tra cuối và điều kiện triển khai

- [ ] Trong môi trường PostgreSQL cô lập, chạy `python -m pytest services/booking-service/tests services/cinema-service/tests services/payment-service/tests services/ai-service/tests/test_chat_booking.py tests/integration/test_live_sales_reporting.py tests/contracts -q`; không chấp nhận test concurrency/migration bị skip do fixture thiếu DB.
- [ ] Chạy full stack hiện có: `python scripts/dev/prepare_messaging.py --test`, sau đó `docker compose -p cinema-migration-tests -f infra/compose/compose.migration-tests.yml run --build --rm service-tests`. Yêu cầu không failure/collection error; xác nhận riêng các test critical không skip.
- [ ] Chạy `npm --prefix apps/web test`, `npm --prefix apps/web run lint`, `npm --prefix apps/web run build`; smoke `npm --prefix apps/web run test:admin`, `npm --prefix apps/web run test:food`, `npm --prefix apps/web run test:payment` với backend đã seed. Chạy thêm chat-booking-flow/seat-map-flow trực tiếp theo cấu hình test hiện có.
- [ ] Rehearse restore rồi migrate/backfill hai lần; so sánh manifest trước/sau, tắt booking-redis và chạy create-show→inventory→hold→checkout→payment→vé, cancel, expire hold chưa checkout và recovery OPEN.
- [ ] Rà lại mọi caller `book_seats_optimistic`, `_require_redis_holds`, `_release_redis`, `BOOKING_REDIS_URL` và fallback AVAILABLE khi thiếu row; runtime Booking không còn các đường này. Giữ các tham chiếu lịch sử cần cho migration/ADR có ghi rõ lịch sử.
- [ ] Báo kết quả checks thực tế và hạn chế, không tuyên bố tăng throughput khi còn show-level lock hoặc chưa benchmark. Triển khai runtime chỉ sau khi người dùng duyệt kết quả và cửa sổ cutover.

## Handoff

Plan và spec đang là đề xuất. Sau khi duyệt, đề xuất thực thi trực tiếp theo thứ tự 1→7 vì schema, contract, Cinema sync và caller phụ thuộc nhau. Không chạy migration/live cutover trong bước lập kế hoạch này.
