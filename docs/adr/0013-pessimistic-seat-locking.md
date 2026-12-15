# ADR 0013 — PostgreSQL pessimistic seat holds

> Đã thay một phần bởi [ADR 0014](0014-row-lock-concurrency.md): bỏ advisory lock theo suất, chỉ còn row lock + ràng buộc.

Ngày: 04/12/2026. Thay thế phần Redis holds của ADR 0012; giữ bốn bảng nghiệp vụ
và ranh giới Cinema/Booking hiện có.

SeatStatus lưu AVAILABLE/HOLD/BOOKED cùng owner/token/deadline/digest. Runtime
không INSERT ghế khi đọc hoặc bán. Cinema tạo suất CLOSED, seed đủ row qua API
nội bộ rồi mới OPEN. Inventory chỉ thêm dòng thiếu, không ghi đè HOLD/BOOKED khi
retry. Row ngoài cấu hình hiện hành được giữ cho lịch sử nhưng không thể chọn.
ACTIVE/INACTIVE vật lý tiếp tục do Cinema quản lý.

Khóa gồm advisory lock theo suất hiện có và row lock theo seat_id, trong transaction
ngắn. Marker per-attempt bảo vệ revalidation/compensation ngoài write locks. Worker
hiện có thu hồi hold và booking hết hạn; hủy đơn nhả đúng token cùng transaction.

Đánh đổi: PostgreSQL chịu phần ghi giữ/nhả, cùng suất vẫn serialize. Đây là thay
đổi tập trung trạng thái, không phải cam kết tăng throughput. Availability cần
write mode để cleanup. Missing inventory HTTP 503; lock timeout/deadlock HTTP
409/code SEAT_LOCK_BUSY, consumer rollback/retry.

Phát hành đồng bộ Booking/Cinema/web/AI; drain Redis holds cũ trước backfill, không
chạy song song hai backend hold. Tiền đã thu nhưng không cấp vé tiếp tục đối soát
qua Payment. [Runbook](../runbooks/pessimistic-seat-locking.md).
