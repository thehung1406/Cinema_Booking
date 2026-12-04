# Email xác nhận đặt vé

Người dùng đã chấp thuận mẫu vé điện tử trong cuộc trò chuyện và yêu cầu triển khai cùng hướng dẫn gửi tự động qua Gmail.

- Giữ luồng xác nhận đơn → event → Notification → SMTP hiện có.
- Thêm HTML bên cạnh bản text; nền kem `#f7f6f3`, đỏ `#c92530`, nội dung rộng tối đa 600px, bảng thông tin và tổng tiền rõ ràng.
- Dữ liệu động phải escape HTML. Không thêm dữ liệu ngoài snapshot, logo ngoài, QR hoặc liên kết giả.
- SMTP hiện có hỗ trợ STARTTLS và login: Gmail dùng cổng 587; hướng dẫn App Password và cấu hình local, không đưa secret vào git hoặc chat.
- Không tự chuyển worker đang chạy sang Gmail khi chưa có tài khoản và credential do người dùng cấu hình.

## Approaches

1. Thêm HTML bằng thư viện chuẩn Python: đã chọn vì đủ dùng và giữ nguyên adapter hiện tại.
2. Thêm template engine hoặc Gmail API/OAuth: tăng dependency và cấu hình, chưa cần cho yêu cầu này.

## Kiểm tra

Kiểm tra MIME text/HTML, dữ liệu tiếng Việt, tiền VND, escape nội dung, snapshot thiếu trường tùy chọn và headers ổn định. Xem bản HTML ở desktop/mobile. Chạy bộ test Notification; không gửi mail ra Internet khi kiểm thử.
