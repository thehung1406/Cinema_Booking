# Hướng dẫn vé điện tử và check-in QR tại rạp — bản chờ duyệt ngày 04/12/2026

Hiển thị vé điện tử: sau khi thanh toán thành công và đơn chuyển sang trạng thái xác nhận (CONFIRMED, đã thanh toán PAID), vé điện tử kèm mã QR (ticket_code) hiển thị tại màn hình kết quả thanh toán (/payment-result) và trong mục Thông tin & đơn vé (/user-info).

Email xác nhận đặt vé: hệ thống gửi email xác nhận có tiêu đề Xác nhận đặt vé #<mã đơn> kèm thông tin mã đơn, tên phim, rạp, phòng chiếu, suất chiếu, danh sách ghế, đồ ăn đã đặt và tổng tiền theo đơn vị VND.

Quy trình check-in QR tại rạp: khán giả xuất trình mã QR vé điện tử trên điện thoại tại quầy soát vé trước giờ chiếu. Nhân viên rạp quét mã QR để kiểm tra hợp lệ và chuyển trạng thái vé từ đã phát hành (ISSUED) sang đã sử dụng (USED).

Quy tắc bảo mật mã QR: mỗi mã QR tương ứng với một ghế trong suất chiếu đã đặt và chỉ được sử dụng một lần. Khán giả không chia sẻ ảnh chụp mã QR công khai để tránh bị người khác sử dụng trước.

Sự cố chưa thấy mã vé: nếu đơn đã xác nhận nhưng chưa tải được mã QR trên trang kết quả, khán giả kiểm tra lại trong mục Thông tin & đơn vé (/user-info) hoặc mang mã đơn tới quầy rạp để nhân viên hỗ trợ.