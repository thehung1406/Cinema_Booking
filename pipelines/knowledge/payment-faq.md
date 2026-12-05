# FAQ thanh toán VNPay và xử lý lỗi giao dịch — bản chờ duyệt ngày 04/12/2026

Cổng thanh toán trực tuyến: sau khi xác nhận tạo đơn vé, hệ thống chuyển hướng người dùng từ trang thanh toán sang cổng VNPay để hoàn tất giao dịch.

Trạng thái đang xử lý (PROCESSING): khi màn hình báo đã thu tiền và đang xác nhận vé, hệ thống sẽ tự động kiểm tra lại sau vài giây. Khách hàng chờ hệ thống cập nhật và không thanh toán lại để tránh bị trừ tiền hai lần.

Trạng thái cần đối soát (REQUIRES_REVIEW): khi hệ thống đã ghi nhận tiền nhưng chưa cấp được vé, khách hàng lưu lại mã đơn (bookingId), liên hệ bộ phận hỗ trợ hoặc quầy rạp để đối soát và không thanh toán lại.

Trạng thái thanh toán thất bại (FAILED): khi cổng VNPay thông báo giao dịch không thành công, khách hàng kiểm tra lại trạng thái đơn và thời hạn giữ ghế trước khi thử thanh toán lại, hoặc chọn lại ghế nếu giữ ghế đã hết hạn.

Trạng thái chờ xác nhận (AWAITING_PAYMENT) và chưa xác minh (UNKNOWN): khi chưa nhận được kết quả thu tiền, mất kết nối hoặc tham số trả về bị lặp, khách hàng kiểm tra lại trạng thái đơn trong mục Thông tin & đơn vé (/user-info) trước khi thực hiện giao dịch khác.

Đơn hết hạn hoặc đã hủy (EXPIRED, CANCELLED): khi đơn quá hạn thanh toán hoặc bị hủy, các ghế đã giữ trong đơn sẽ được trả lại trạng thái trống để khách hàng khác có thể đặt.