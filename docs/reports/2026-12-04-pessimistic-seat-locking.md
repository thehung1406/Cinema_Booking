# Kết quả chuyển giữ ghế sang pessimistic locking

Ngày 04/12/2026. Thực hiện trên nhánh `codex/pessimistic-seat-locking`, đã merge local vào `main` theo yêu cầu người dùng (merge commit `c1cce75`). Chưa migrate database đang phục vụ hoặc push.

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
5. Chưa chạy cutover/rehearsal restore trên database đang phục vụ. Cần drain, backup và cửa sổ phát hành theo runbook; ứng dụng hiện tại chưa sử dụng code mới. Không tuyên bố tăng throughput vì vẫn giữ advisory lock theo suất cho các trigger hiện có.

## Hai chi tiết nhỏ để sau

- Thông báo lỗi CLI copy Booking vẫn nhắc booking_010, trong khi model mới cần booking_012; runbook chỉ rõ booking_012.
- JSON đầu ra bootstrap Cinema vẫn gọi trường đếm là `published`, dù suất được khởi tạo CLOSED; trạng thái database và test đúng.

## Điều kiện trước khi phát hành

Làm theo `docs/runbooks/pessimistic-seat-locking.md`: rehearsal trên bản restore độc lập, drain hold/PENDING/events và đối soát payment, backup, đóng writers, schema012, dry-run/apply/verify inventory rồi phát hành đồng bộ caller. Sau migration không chạy binary Booking cũ trên schema mới. Chưa thực hiện các bước này trên hệ thống đang phục vụ.

## Kiểm tra sau merge local

Đã fetch và tích hợp commit mới `4d796d8` của origin/main (sửa explicit film/showtime routing). Khôi phục local chat.py bằng cách giữ phần trình bày hội thoại/log hiện tại và ghép routing mới; các thay đổi tracked local khác được đối chiếu patch trước/sau và giữ nguyên. Web/AI đang chỉnh sửa vẫn chưa commit.

Web chạy lại: 41 passed. Nhóm AI API, chat regressions, chat booking, hold-token, conversational replies và pessimistic holds/checkout/review chạy lại: **189 passed, 2 deselected**, 6 warnings, 40,32 giây. Hai test bị loại là các lỗi capture log AI đã tái hiện trước đó, tiếp tục thất bại trong lượt kiểm tra đầu sau merge; không thuộc thay đổi giữ ghế. Lượt đầu thiếu AI_REDIS_URL của harness, đã bổ sung cấu hình test và chạy lại; không dùng Redis cho Booking. Các lỗi định tuyến AI trước đó đã đạt sau khi lấy commit mới của main.
