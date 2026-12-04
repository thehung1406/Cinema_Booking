# Chuyển giữ ghế sang pessimistic locking

Ngày: 04/12/2026. Trạng thái: đã duyệt, thực hiện code và cutover Docker local theo yêu cầu người dùng để test. Kết quả thực thi: `docs/reports/2026-12-04-pessimistic-seat-locking.md`.

## Yêu cầu đã chọn

- Dùng pessimistic locking thay Redis holds và optimistic update khi bán ghế.
- `seat_status` chứa đầy đủ ghế cho mỗi suất chiếu; không có dòng không được hiểu là `AVAILABLE`.
- Tạo suất chiếu ở quản trị phải khởi tạo đủ dữ liệu ghế trước khi mở bán.
- Sửa các API và caller liên quan; giữ thời hạn thanh toán hiện tại tối đa 600 giây từ lúc giữ ghế.

## Hiện trạng trước thay đổi và phạm vi

Cinema sở hữu phòng, ghế, suất chiếu trong database riêng. Booking sở hữu bốn bảng nghiệp vụ `bookings`, `tickets`, `booking_food_items`, `seat_status`. `reservations.py` giữ ghế bằng Redis Lua/TTL; `availability()` suy ra AVAILABLE khi không có dòng. Payment dùng `book_seats_optimistic()` và có nhánh INSERT khi thiếu dòng. `worker.py` đã chạy định kỳ nhưng chỉ tìm booking PENDING hết hạn, chưa tìm hold không có booking.

Cinema tạo suất trong `service.mutate()` và hiện tự mở bán ngay nếu hợp lệ. Cinema chỉnh cấu hình dưới khóa phòng độc quyền, hỏi state Booking; Booking đọc Cinema dưới khóa phòng chia sẻ. Trigger Booking và các thao tác checkout/payment/expiry còn dùng advisory lock theo suất 7810. Phải tính cả các khóa này, không chỉ thêm `FOR UPDATE` vào một hàm.

## Approaches

1. Redis + database: ít thay đổi hơn nhưng vẫn tách quyền giữ ghế giữa hai nơi, không đạt yêu cầu đã chọn.
2. PostgreSQL optimistic: tập trung trạng thái nhưng cần xử lý version conflict, không phải phương án người dùng chọn.
3. PostgreSQL pessimistic: phương án đã chọn; transaction ngắn khóa dòng, ghi trạng thái giữ ghế và commit. Thêm khởi tạo inventory và thu hồi hold hết hạn trong database.

Không giữ transaction mở 10 phút. Không dùng transaction timeout làm thời hạn nghiệp vụ. Không thêm bảng reservations/gates, scheduler hoặc dependency mới. Redis của Identity/AI và các dịch vụ khác nằm ngoài phạm vi xóa.

## Dữ liệu và bất biến

- Giữ unique `(showtime_id, seat_id)`.
- `seat_status.status` lưu trạng thái đặt vé: `AVAILABLE`, `HOLD`, `BOOKED`. Tạo row AVAILABLE cho mọi ghế trong cấu hình, kể cả ghế vật lý INACTIVE. API vẫn trả UNAVAILABLE nếu ghế/phòng không hoạt động, suất đóng hoặc đã bắt đầu; trạng thái vật lý tiếp tục do Cinema quản lý. Không biến dòng BOOKED thành trạng thái khác.
- Thêm `hold_by_user_id`, `hold_token` (UUID), `hold_expired_at` (timestamptz), `hold_configuration_digest`, `hold_attempt_id` (UUID nullable) trên `seat_status`. HOLD phải có đủ bốn trường đầu; trạng thái khác phải xóa cả năm trường. `hold_attempt_id` chỉ có giá trị trong bước đang kiểm tra lại cấu hình; chỉ nhóm đã xác thực mới được checkout.
- Thêm `bookings.hold_token` nullable để giữ liên kết lượt giữ cho booking mới. Booking cũ không bị viết lại digest/facts; booking mới bắt buộc có token. Token sau khi tạo booking là immutable.
- Giữ cột `version` hiện có để tránh phá schema/adapter lịch sử; không còn dùng `WHERE version = ...` để quyết định cập nhật ghế. Version có thể tăng để theo dõi thay đổi, không là cơ chế chống tranh chấp.
- Một user/suất có một nhóm hold đang hiệu lực: cùng token, digest và deadline. Thêm ghế không gia hạn deadline; giới hạn cả nhóm 20 ghế; `require_exact_selection` giữ nguyên ý nghĩa.
- Nếu nhóm còn marker từ attempt khác, hold mới/retry không được mượn marker hoặc công bố thành công; trả SEAT_LOCK_BUSY để client thử lại sau. Cần kiểm tra cả request không thêm ghế nào.
- Ghế BOOKED không được nhả, xóa hoặc gán lại; giữ các trigger bảo vệ checkout facts, vé, accepted payment và payment result.
- Thiếu bất kỳ ghế dự kiến nào trong inventory: API trả 503 với thông báo dữ liệu ghế chưa sẵn sàng. Không tự INSERT khi đọc/hold/checkout/payment. Ghế không thuộc cấu hình hoặc tranh chấp quyền giữ: 409; request sai cấu trúc: 422/400 theo contract hiện tại.
- Tạo index theo `hold_expired_at` với predicate `status = 'HOLD'`, thêm index phục vụ lookup nhóm hold theo suất/user. Không đưa `now()` vào predicate index.

## Khóa và thời hạn

Mọi thao tác thay đổi row ghế đã tồn tại dùng `SELECT ... FOR UPDATE`, sắp xếp `seat_id`. Khởi tạo row còn thiếu dùng INSERT dưới show lock và unique constraint. Giữ advisory lock theo suất cho giai đoạn chuyển đổi vì trigger và luồng quản trị hiện có phụ thuộc nó; không hứa tăng song song giữa các ghế trong cùng suất ở giai đoạn này.

Thứ tự khóa: khóa idempotency/payment nếu có → khóa suất 7810 → booking theo ID → ghế theo seat_id → thay đổi vé/outbox. Các helper ghế không tự khóa booking sau khi đã khóa ghế. Áp dụng `SET LOCAL lock_timeout = '5s'` trước khi chờ khóa; HTTP trả 409 với `detail: {code: "SEAT_LOCK_BUSY", message: "Ghế đang được xử lý. Vui lòng thử lại."}` cho lock timeout/deadlock sau rollback. Web/AI giữ nguyên key/body/token khi thử lại lỗi này; không coi mọi 409 là hold hết hiệu lực. Consumer dùng cơ chế retry DBAPIError hiện có, không HTTP mapping.

Không gọi Cinema/Catalog/Identity HTTP khi đang giữ write lock Booking. Đồng hồ quyết định hiệu lực là giờ database được lấy sau khi lấy khóa, không phải timestamp từ client hoặc timestamp trước khi chờ khóa. Deadline mới = giờ database + `hold_seconds` (mặc định 600); checkout không cấp thêm 600 giây.

## Luồng giữ, đọc, nhả và hết hạn

1. Đọc SalesRead từ Cinema để lấy danh sách ghế và metadata; kết thúc read transaction trước khi gọi dependency tiếp theo.
2. Transaction ngắn: khóa suất; expire booking cũ; khóa nhóm hold hiện tại và ghế yêu cầu; kiểm tra đủ dòng, khả năng bán, owner, số lượng; thu hồi hold hết hạn; lưu HOLD/token/deadline/digest. Các ghế vừa thêm mang hold_attempt_id riêng lần gọi, ghế đã giữ hợp lệ trước đó không đổi. Commit cả nhóm hoặc rollback cả nhóm.
3. Sau commit HOLD, đọc lại Cinema khi không có write lock. Transaction cuối khóa lại suất/row, lấy giờ database mới, kiểm tra toàn bộ requested_ids (không chỉ added_ids): đủ row, owner/token/deadline, exact-selection nếu yêu cầu, giờ bắt đầu suất chưa qua và không có marker attempt khác. Sau đó xóa marker của đúng attempt để công bố thành công. Nếu cấu hình đổi, suất đóng, đọc lại lỗi, một ghế cũ đã bị release hoặc row đã đổi chủ, nhả bù chỉ added_ids còn khớp cả token lẫn attempt; bảo toàn ghế đã giữ trước lần gọi, row đã có PENDING booking và BOOKED. Không xóa marker của request khác. Chỉ token nhóm không đủ vì user có thể release/re-add một ghế mà token nhóm vẫn giữ nguyên. Compensation lỗi database thì hold/marker vẫn bị giới hạn bởi deadline và worker.
4. Availability lấy row của mọi ghế theo suất từ `seat_status`, kiểm tra có đủ các ID của SalesRead; row dư không nằm trong cấu hình hiện tại không được dùng để hiển thị/chọn ghế. Trạng thái, owner và deadline từ row; tên/loại/giá và ACTIVE/INACTIVE tiếp tục từ Cinema. Hold hết hạn được xử lý qua transaction expiry ngắn trước khi trả kết quả; sau đó tải lại row, không tạo AVAILABLE từ việc thiếu dữ liệu. Áp dụng điều kiện phòng/ghế hoạt động và suất đóng/past khi trình bày khả năng chọn ghế, nhưng giữ BOOKED và hold còn hiệu lực. Nhóm đang có hold_attempt_id không được công bố token checkout hợp lệ; checkout luôn kiểm marker kể cả client còn token cũ.
5. Release/cancel-hold khóa dòng rồi kiểm tra user + token. Request token cũ không nhả hold mới; trả số ghế thực sự nhả (có thể 0). Hold đang gắn booking PENDING không được nhả bằng API ghế; phải hủy booking.
6. Mở rộng `worker.tick()` đang có để tìm hợp của suất có booking PENDING hết hạn và suất có HOLD hết hạn (kể cả chưa checkout). Giữ vòng lặp 1 giây hiện tại; xử lý theo suất, giới hạn lô 100 suất/tick, thứ tự ổn định. Mỗi suất dùng transaction ngắn và cùng thứ tự khóa với payment/cancel. Có thể tăng khoảng quét sau khi đo, không cần cron mới.
7. Khi truy cập suất để hold/đọc availability, gọi cùng helper expiry để không phụ thuộc worker có chạy đúng lúc. Hết hạn booking, cancel vé PENDING, nhả đúng token và ghi BookingExpired trong cùng transaction; không chạm BOOKED hoặc lượt giữ mới. Availability được gọi cả từ options/facts/internal tool: mỗi suất phải commit/đóng transaction expiry trước HTTP Cinema của suất/trang kế tiếp. Khi writes_enabled=False, không chạy cleanup qua GET/tool; trả 503 cho API availability/options phụ thuộc cleanup, còn API inventory/migration read-only vẫn phục vụ backfill.

## Checkout và payment

- Checkout nhận `holdToken`, kiểm tra đúng user, toàn bộ tập ghế, token, digest, không còn hold_attempt_id trên nhóm và deadline còn hiệu lực dưới khóa. Lưu token lên booking; expires_at bằng deadline của hold. Giữ prefetch dependency ngoài write lock, idempotency và immutable pricing facts.
- Replay idempotency đã commit không cần token còn hiệu lực hoặc dependency còn hoạt động. Token là phần request identity cho yêu cầu mới; payload retry đã lưu phải được gửi nguyên vẹn. Với key không truyền, derive `hold:{showtime_id}:{hold_token}` trước dependency và replay theo key này.
- Hỗ trợ replay legacy qua cutover: schema nhận holdToken optional, nhưng thiếu token chỉ được replay booking cũ có hold_token NULL khi explicit Idempotency-Key và request_hash legacy khớp. Yêu cầu tạo mới không có token trả 422. Không tự gắn token vào đơn cũ hoặc sửa request_hash/digest cũ. Legacy request không key/không token không thể định danh an toàn; khách tra đơn đã tạo qua lịch sử, không tạo lại đơn mới.
- PaymentCaptured khóa booking và toàn bộ ghế; xác minh ghế HOLD thuộc booking.hold_token/user và còn hạn tại thời điểm xử lý như chính sách hiện tại; không đổi sang chính sách dựa collected_at trong refactor này.
- Chuyển tất cả HOLD → BOOKED, xóa metadata hold, xác nhận booking, phát vé và outbox trong một transaction. Không INSERT ghế thiếu và không gọi Redis/Cinema khi xác nhận.
- Nếu ghế sai owner/token/trạng thái hoặc hết hạn, không có cập nhật BOOKED một phần; giữ outcome REJECTED và quy trình Payment đối soát/hoàn tiền hiện có. Callback lặp không cấp thêm vé. Nếu thiếu row của ghế trong tickets, coi là lỗi integrity cần sửa: HTTP caller trả 503, consumer chuyển lỗi miền InventoryNotReadyError thành RetryableEventError để rollback/requeue theo chính sách broker hiện có; không ném HTTPException vào consumer. Payment chỉ kiểm đủ row của tập vé booking đã lưu, không gọi Cinema để kiểm kê ghế ngoài đơn. Deadlock/lock timeout tại consumer giữ DBAPIError để cơ chế retry hiện có xử lý.
- Hủy booking hoặc thất bại kết thúc đơn nhả đúng token trong cùng transaction cập nhật booking/vé. Timeout trình duyệt không tự coi là thanh toán thất bại. Nếu cho thử thanh toán lại, vẫn dùng deadline gốc.

## API và caller

Giữ URL public đang có, đổi nội dung thực thi:

| API | Contract đích |
| --- | --- |
| GET `/seats/showtime/{id}` | Trạng thái từ row; thêm hold_token chỉ cho owner, không lộ token của người khác; thiếu inventory trả 503 |
| GET `/seats/showtime/{id}/available-count` | Cùng nguồn và điều kiện với availability |
| POST `/seats/hold` | Response mỗi ghế thêm hold_token; cùng nhóm phải cùng token/deadline |
| POST `/seats/release` | Bắt buộc hold_token, vẫn chấp nhận hold_expired_at hiện có để đối chiếu bổ sung |
| DELETE `/seats/showtime/{id}/cancel-hold` | Bắt buộc query hold_token, scope user lấy từ auth |
| POST `/bookings` | holdToken bắt buộc về nghiệp vụ cho checkout mới; optional trong schema chỉ phục vụ legacy replay có explicit key |
| GET `/internal/v1/sales/{id}/state` | Đếm live_holds từ PostgreSQL, không đọc Redis hoặc gọi Cinema |

Đây là thay đổi contract cần phát hành đồng bộ Booking/web/AI; không giữ đường release không có token có thể nhả nhầm lượt mới. Token lấy từ kết quả API và state đã xác thực, không để LLM tự tạo. Cập nhật form chọn ghế, mua đồ ăn/checkout, chat booking và AI BookingTools; giữ layout hiện tại. Header idempotency và payment event public không đổi.

Thêm PUT `/internal/v1/sales/{id}/seat-inventory`, caller chỉ Cinema/operator, payload SalesRead với ID phải khớp path. Endpoint không gọi ngược Cinema; khóa suất và INSERT các cặp còn thiếu với ON CONFLICT DO NOTHING. Response 200 `{showtime_id, seat_count, configuration_digest}` xác nhận đủ row cho payload đó, không tuyên bố payload là cấu hình mới nhất. Không UPDATE/DELETE row đã có, không reset HOLD/BOOKED, không đồng bộ trạng thái vật lý vào state đặt vé. Row dư được giữ nhưng bỏ qua khi hiển thị/hold. Nhờ vậy request sync cũ đến muộn sau timeout chỉ có thể bổ sung row không dùng, không ghi đè cấu hình mới; không cần bảng metadata/fencing. Chỉ API khởi tạo/backfill được INSERT, read API không được.

## Tạo/sửa suất chiếu và khôi phục lỗi

Do hai database khác nhau, không tuyên bố commit nguyên tử xuyên Cinema và Booking.

- SHOW_CREATE: dưới room lock hiện có, validate và lưu suất CLOSED; commit Cinema; gửi SalesRead payload cho Booking inventory endpoint; kiểm tra ACK đầy đủ; sau đó mở bán nếu may_open. API 201 chỉ sau khi đủ row; suất hợp lệ nhưng chưa đủ ghế bán được vẫn CLOSED.
- Nếu Booking lỗi/timeout hoặc Cinema lỗi sau khi Booking đã seed: suất tồn tại CLOSED; trả 503 với `detail: {code: "SEAT_INVENTORY_NOT_READY", message: "Suất đã được lưu nhưng chưa sẵn sàng mở bán. Hãy thử mở bán lại.", showtime_id: id}`, giữ dữ liệu để retry. Admin nhận lỗi này phải reload và đóng form create đã được lưu, hiển thị ID/thao tác Mở bán; không tự POST create lại. Dùng thao tác sales/open hiện có để chạy lại sync idempotent rồi mở.
- OPEN/PUBLISH luôn bảo đảm inventory đã sync đầy đủ rồi mới OPEN. CLOSE chặn hold mới; booking hiện có vẫn thanh toán được.
- Thêm POST `/admin/showtimes/{id}/seat-inventory/sync`, quyền showtimes.manage, để khởi tạo/bổ sung row mà không mở bán. Hoạt động với suất CLOSED, quá khứ hoặc 0 ghế; trả ACK kèm sales_state giữ nguyên. Error sync nhiều suất trả thêm affected_showtime_ids để admin/operator repair từng suất; không dựa duy nhất vào OPEN vì OPEN không hợp lệ với suất quá khứ/0 ghế. Thêm thao tác Đồng bộ ghế trong quản trị khi cần recovery, không tự mở suất đã chủ đích đóng.
- Thêm ghế hoặc đổi phòng suất: validate các tham chiếu trước; lưu CLOSED cho toàn bộ suất bị ảnh hưởng, commit mutation, ensure đủ row của cấu hình mới dưới room lock hiện có; chỉ mở lại các suất trước đó OPEN khi tất cả ACK thành công. Nếu sync dở dang, giữ tất cả CLOSED và cho retry OPEN; không reset ghế đã bán hoặc xóa vé lịch sử. Room locks là session-level nên phải được giữ qua các commit và giải phóng ở finally.
- Xóa/đổi trạng thái ghế vật lý, xóa suất giữ quy tắc tham chiếu và state guards hiện có; không xóa row seat_status hoặc chuyển BOOKED để đồng bộ. Row không còn trong cấu hình không thể được hold vì API luôn validate ID với cấu hình hiện hành. Thay đổi giá/tên/ACTIVE state không thêm ID vẫn dùng live-read/configuration-digest guard; không cần nhân bản bảng giá hoặc trạng thái vật lý vào Booking.
- Race giữ ghế với chỉnh cấu hình phải được kiểm tra cả hai thứ tự: hoặc hold hợp lệ làm edit bị chặn, hoặc edit đã xảy ra làm hold cũ bị từ chối và bù đúng token. State/sync endpoint không gọi Cinema, tránh chu kỳ khóa liên dịch vụ.
- Hold đang bay có thể tuyến tính hóa trước CLOSE nếu Cinema reread đã thấy OPEN trước CLOSE; mọi hold bắt đầu sau CLOSE đã commit phải bị chặn. Marker HOLD tạm vẫn được tính trong live_holds để chặn mutation gây đổi cấu hình.
- `cinema_service.migrate.bootstrap()` còn đường mở suất trực tiếp: sửa để ensure inventory trước OPEN hoặc giữ CLOSED cho tới backfill. Không để bootstrap/seed trở thành đường bypass quy tắc đủ row.

## Backfill và cutover

Tạo migration mới `booking_012`; không sửa migration đã phát hành. Schema upgrade không được tự HTTP sang Cinema và từ chối cutover khi còn PENDING chưa drain. Thêm CLI `booking_service.seat_inventory` có `--dry-run` mặc định và `--apply --frozen`; apply yêu cầu cờ frozen, Cinema migration-state xác nhận writes_enabled=False và Booking settings cũng writes_enabled=False. CLI gọi API Cinema bằng credential nội bộ, chỉ ghi Booking DB.

Thêm GET `/internal/v1/seat-inventories` tại Cinema, chỉ operator, phân trang `after_id`/`limit` tối đa 200, gồm mọi suất chưa soft-delete, kể cả CLOSED/past; trả SalesRead theo ID tăng dần và cursor. Không tái sử dụng endpoint chỉ liệt kê suất tương lai đang OPEN. Booking CLI kiểm kê đầy đủ ghế các suất này; giữ nguyên row BOOKED và row lịch sử của suất đã xóa. Nếu thiếu ghế BOOKED trong cấu hình nguồn, báo lệch và dừng, không tự xóa hoặc làm AVAILABLE.

Cutover: chặn hold/checkout mới và sửa Cinema → vẫn cho đơn cũ/payment hoàn tất → chờ hết mọi Redis hold còn hiệu lực, hết PENDING và drain event/đối soát PAID → dừng writer/consumer/worker → backup → migrate schema → dry-run/backfill apply/verify → khởi động đồng bộ code mới → smoke → mở ghi. Không có giai đoạn hai backend hold cùng ghi. Không import hold Redis bằng suy đoán. Giữ container/volume Redis cũ dừng để phục hồi, không xóa volume trong đợt này.

Backfill xuất manifest không chứa bí mật: số suất/ghế kỳ vọng, số row thêm, số BOOKED bảo toàn, lệch inventory. Chạy lại không thêm trùng, không đổi lịch sử, không phát lại event. Readiness Booking bỏ Redis và kiểm tra cột/constraint schema mới. Xóa dependency Redis riêng Booking trong config/compose/test fixture; Redis Identity/AI vẫn nguyên.

## Tiêu chí chấp nhận

1. Hai transaction tranh cùng ghế: chỉ một hold thành công; nhóm một ghế lỗi không giữ dở các ghế khác.
2. Thiếu một row: availability/count/hold/checkout/payment không suy ra AVAILABLE hoặc tự INSERT.
3. Worker nhả được hold chưa có booking; deadline không gia hạn khi thêm ghế/checkout/retry.
4. Payment-vs-expiry, cancel-vs-payment và stale-token release không bán trùng/nhả nhầm; callback lặp không phát thêm vé.
5. Tạo suất trả thành công thì đủ inventory; lỗi giữa hai service để CLOSED và OPEN retry khôi phục, kể cả ACK bị mất. Suất quá khứ/CLOSED chủ đích/0 ghế repair bằng sync-only, không tự OPEN. Sync payload cũ đến sau payload mới không đổi row hiện hữu.
6. Sửa membership/room không bỏ thiếu row hoặc reset BOOKED; edit-vs-hold không deadlock liên dịch vụ. Hold chưa finalize không checkout được; stale compensation không nhả ghế đã release/re-add trong attempt mới dù cùng token nhóm.
7. Booking readiness/hold/payment chạy khi booking-redis tắt. Backfill idempotent, bảo toàn dữ liệu lịch sử và bốn bảng nghiệp vụ.

## Quyết định đề xuất để người dùng duyệt

Các chi tiết do người lập plan đề xuất: tách trạng thái đặt vé ở seat_status khỏi ACTIVE/INACTIVE vật lý ở Cinema; inventory chỉ bổ sung row, không xóa/ghi đè; token bắt buộc cho release/checkout mới và attempt marker cho revalidation; giữ advisory lock theo suất ở giai đoạn này; reuse worker 1 giây, tối đa 100 suất/tick; timeout khóa 5 giây; tạo suất CLOSED trước khi sync; cutover dừng ghi có drain, không chuyển nóng Redis holds. Các lựa chọn này chưa phải yêu cầu nguyên văn của người dùng.
