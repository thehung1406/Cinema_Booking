# Kết quả chuyển giữ ghế sang pessimistic locking

Ngày 04/12/2026. Thực hiện trên nhánh `codex/pessimistic-seat-locking`, đã merge local vào `main` theo yêu cầu người dùng (merge commit `c1cce75`). Sau yêu cầu build và chạy để test, đã cutover Docker local sang bản mới; chưa push.

## Hành vi đã thay đổi

- PostgreSQL giữ quyền sở hữu ghế bằng HOLD, token và deadline. Khóa trong transaction ngắn, không giữ transaction trong 10 phút. Checkout không gia hạn thời gian; callback muộn hoặc token cũ không được lấy ghế của lượt mới.
- Mỗi ghế trong cấu hình suất phải có row `seat_status`. Thiếu row trả lỗi inventory chưa sẵn sàng, không suy ra AVAILABLE và không tự tạo row trong luồng bán.
- Cinema tạo/cập nhật suất ở CLOSED, đồng bộ inventory rồi mới OPEN. Mất ACK hoặc đồng bộ thất bại giữ CLOSED, quản trị có thao tác Đồng bộ ghế để khôi phục, tránh POST tạo lại.
- Hủy đơn hoặc payment bị từ chối giải phóng đúng lượt giữ trong transaction. Worker và API thu hồi hold quá hạn, kể cả hold chưa có booking.
- Web/chat/AI truyền token xuyên suốt. Retry giữ nguyên payload và idempotency key khi mất phản hồi hoặc gặp SEAT_LOCK_BUSY. Điều hướng cũ không tự nhận token của lượt mới.
- Gỡ Redis riêng Booking khỏi code/dependency/Compose; Redis của AI/Identity giữ nguyên. Migration booking_012, CLI backfill, contracts, readiness, ADR và runbook đã cập nhật.

## Kiểm tra

Nhóm cuối đạt **296 passed, 0 failed, 0 skipped**, 9 warnings, 287,91 giây. Bao gồm toàn bộ Booking/Cinema/Payment tests, contracts, integration, AI chat booking và hold-token boundary. Môi trường là project Docker riêng `cinema-seat-lock-validation`, PostgreSQL 16 và dependencies thật, không dùng database đang phục vụ.

- Web: 41 unit tests đạt; lint và production build đạt.
- Browser Chrome: chat-booking-flow, chat-seat-map-flow, food-flow, admin-flow, payment-flow và stale-token regression đạt. Coverage có mobile/desktop, lost response, retry/reload, expiry, partial admin save và khôi phục đồng bộ.
- Ba regression bổ sung đạt: final hold kiểm lại ghế cũ đã bị nhả; backfill từ chối BOOKED ngoài cấu hình; export bao gồm CLOSED/past và manifest độc lập.
- Lượt trước của nhóm cuối có 292 passed và một fixture thời gian chưa patch `bookings.db_now`, chỉ patch giờ trong module reservations. Đã sửa fixture để cả hai dùng cùng giờ DB giả lập; toàn bộ 296 test chạy lại đạt.
- Full suite lần đầu: 861 passed, 14 failed, không skipped. Sáu lỗi là review regressions được thêm khi tiến trình đã import code cũ; một fixture payment còn giả định xóa row khi nhả ghế; đã sửa và chạy lại nhóm liên quan. Bảy lỗi AI ngoài phạm vi vẫn tái hiện khi thay riêng BookingTools bằng bản trước thay đổi (7 failed, 78 deselected): ba lỗi TestClient shutdown, hai lỗi chọn tool cho câu hỏi live facts và hai lỗi capture log. Không sửa các thay đổi AI đang được thực hiện riêng.
- Fresh review: không có Critical. Các Important đã được tái hiện RED rồi sửa GREEN, gồm deadline theo DB, lock timeout, inventory đầy đủ, backfill/freeze/manifest, worker tiến qua nhóm lỗi, stale token và admin partial save.
- `git diff --check` đạt. Không còn các đường runtime Booking dùng `book_seats_optimistic`, `_require_redis_holds`, `_release_redis` hoặc BOOKING_REDIS_URL. Một test cố ý đặt Redis URL không truy cập được để chứng minh không phụ thuộc Redis.

## Quyết định trong thực thi

1. Dùng nhánh mới ngay trong checkout có thay đổi sẵn để tích hợp web/AI hiện tại. Không reset dữ liệu của người dùng; nếu sai có nguy cơ bỏ sót phần tích hợp vốn không có trong worktree mới.
2. Giữ các file web/AI có thay đổi sẵn ở trạng thái chưa commit để tránh đưa công việc khác vào commit tính năng. Đổi lại cần kiểm tra diff khi tách commit hoặc merge; baseline diff được giữ trong scratch của kế hoạch.
3. Chạy các test PostgreSQL tuần tự hoặc database riêng vì advisory lock dùng chung giữa các schema. Nếu giả định này sai có thể che lỗi concurrency; các test race chuyên biệt vẫn chạy và xác minh cạnh tranh thật.
4. Backfill phải có tổng số suất/hash ID độc lập và kiểm tra cả API Booking đang frozen. Đổi lại cần phát hành CLI/Cinema/Booking đồng bộ; manifest hoặc freeze không khớp sẽ dừng thay vì áp dụng một phần.
5. Ở giai đoạn hoàn thiện code, hoãn cutover để chờ yêu cầu chạy môi trường của người dùng. Sau yêu cầu đó đã thực hiện drain, backup, rehearsal restore và cutover Docker local như biên bản bên dưới. Không tuyên bố tăng throughput vì vẫn giữ advisory lock theo suất cho các trigger hiện có.

## Hai chi tiết nhỏ để sau

- Thông báo lỗi CLI copy Booking vẫn nhắc booking_010, trong khi model mới cần booking_012; runbook chỉ rõ booking_012.
- JSON đầu ra bootstrap Cinema vẫn gọi trường đếm là `published`, dù suất được khởi tạo CLOSED; trạng thái database và test đúng.

## Điều kiện trước khi phát hành

Làm theo `docs/runbooks/pessimistic-seat-locking.md`: rehearsal trên bản restore độc lập, drain hold/PENDING/events và đối soát payment, backup, đóng writers, schema012, dry-run/apply/verify inventory rồi phát hành đồng bộ caller. Sau migration không chạy binary Booking cũ trên schema mới. Phần bên dưới ghi việc áp dụng các bước này cho môi trường Docker local sau khi người dùng yêu cầu chạy để test.

## Kiểm tra sau merge local

Đã fetch và tích hợp commit mới `4d796d8` của origin/main (sửa explicit film/showtime routing). Khôi phục local chat.py bằng cách giữ phần trình bày hội thoại/log hiện tại và ghép routing mới; các thay đổi tracked local khác được đối chiếu patch trước/sau và giữ nguyên. Web/AI đang chỉnh sửa vẫn chưa commit.

Web chạy lại: 41 passed. Nhóm AI API, chat regressions, chat booking, hold-token, conversational replies và pessimistic holds/checkout/review chạy lại: **189 passed, 2 deselected**, 6 warnings, 40,32 giây. Hai test bị loại là các lỗi capture log AI đã tái hiện trước đó, tiếp tục thất bại trong lượt kiểm tra đầu sau merge; không thuộc thay đổi giữ ghế. Lượt đầu thiếu AI_REDIS_URL của harness, đã bổ sung cấu hình test và chạy lại; không dùng Redis cho Booking. Các lỗi định tuyến AI trước đó đã đạt sau khi lấy commit mới của main.

## Đã chạy bản mới trên Docker local

Người dùng yêu cầu chạy để test sau khi build bốn image Booking, Cinema, AI graph runtime và web. Đã giữ nguyên cấu hình graph và các dịch vụ/database không thuộc đợt thay đổi.

- Trước cutover: PENDING booking = 0, Redis holds = 0, Booking outbox chưa publish = 0, PAID chưa có fulfillment = 0. Tạm dừng ingress và các writers liên quan, không ép hủy đơn còn hiệu lực.
- Backup custom-format cho Booking, Cinema, Payment tại `.local/seat-lock-cutover-20261204/{booking,cinema,payment}.dump`. Thông tin checksum, image cũ, dấu vân tay lịch sử và log thao tác giữ cùng thư mục local được git-ignore; không commit dữ liệu hoặc credentials.
- Restore backup Booking vào PostgreSQL độc lập và thử nâng lên booking_012 thành công; sau đó nâng database local lên booking_012. API Booking/Cinema mới được chạy đóng ghi trước khi seed.
- Export có **754 suất**, **18.714 ghế**; thêm **18.667 row** còn thiếu. Apply hai lần trên bản restore và hai lần trên database local; dry-run cuối đều missing_seats = 0, booked_preserved = 5. Không xóa/reset row cũ.
- Dấu vân tay đối chiếu sau backfill và sau smoke khớp cho bookings, tickets, food, inbox/outbox và toàn bộ 47 row ghế ban đầu. Bảo toàn 4 đơn CONFIRMED/PAID và 5 ghế BOOKED.
- Khởi động image mới cho Booking API/worker/relay/payment-consumer, Cinema, AI và web; mở ghi trở lại, khởi động lại Payment/gateway. Redis riêng Booking đã dừng, giữ container/dữ liệu để phục hồi; AI/Identity Redis vẫn chạy.
- Smoke qua web/gateway/API thật với tài khoản local test: bundle có token, đăng nhập, availability → HOLD kèm token/deadline tối đa 600s → release → giữ mới có token mới → token cũ nhả 0 ghế → release mới và AVAILABLE. Token không lộ cho người đọc ẩn danh. Dùng ghế mới backfill ở suất 62; không tạo booking hoặc payment, không để lại hold.

Địa chỉ test: `http://localhost:5173`. Schema đã đổi, muốn quay lại binary cũ phải thực hiện quy trình phục hồi có đối soát; không chỉ đổi image về bản cũ.

## Xác minh tool AI và giao diện thật sau cutover

Theo câu hỏi kiểm tra của người dùng, chạy tool `get_seat_availability` bằng ReadSession/run_tool của container AI đang phục vụ, gọi owner API thật. Trên suất 62, số ghế khớp web: 8/8 → giữ qua `/ai/booking/hold` còn 7/8 → hủy/nhả về 8/8. Token AI trả về khớp trạng thái HOLD mà API web đọc được.

Đã tạo đơn test **#11** qua `/ai/booking/checkout`, truyền token server; retry cùng body/key trả đúng cùng booking. Token lưu trên booking khớp hold. Hủy ngay bằng API quản trị: đơn CANCELLED, ghế AVAILABLE, AI/web đều thấy lại số trống ban đầu. Token cũ không nhả được lượt mới. Không gọi Payment gateway; database Payment không có bản ghi cho đơn #11. Tổng BOOKED vẫn 5. Đơn test hủy được giữ làm dấu vết kiểm thử trong tài khoản local test.

Chrome headless trên web Docker thật cũng đạt: chọn ghế → HOLD → reload khôi phục lựa chọn/token → chuyển sang đồ ăn với nguyên token và nút checkout hợp lệ → quay lại nhả bằng token. Giao diện chat khôi phục draft của cùng tài khoản test, tải sơ đồ thật, gọi AI hold, lưu token trong draft rồi gọi AI release thành công. Không mock response API; không để lại hold. Test này kiểm tra draft/booking UI trực tiếp, không gọi LLM để sinh câu trả lời hội thoại.
