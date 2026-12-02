# Quy ước hình / Figure conventions

> Trạng thái: **Đề xuất để sinh viên xác nhận** (có hiệu lực cho bộ ảnh vừa dựng trong `docs/images/thesis/`; đổi quy ước tại đây trước nếu muốn vẽ lại).

| Mục / Item | Quy ước / Convention |
|---|---|
| Công cụ cho từng loại hình / Tool for each kind of figure | Sơ đồ UML (Use Case, Tuần tự, Kiến trúc, Outbox/Inbox, CI): script Python `Pillow` (`docs/diagrams/render_thesis_figures.py`); Lớp thực thể & ERD: xuất từ Visual Paradigm / script tương thích; Giao diện: chụp trình duyệt trạng thái đã tải đủ dữ liệu |
| Tệp kiểu dùng chung / Shared style file | Hằng số màu, cỡ chữ, nét vẽ tập trung trong `docs/diagrams/render_thesis_figures.py` |
| Phông, cỡ chữ khi in / Font, printed text size | Arial (không chân, hỗ trợ đủ tiếng Việt), cỡ chữ hiển thị khi in đạt từ `8–10 pt` trở lên, không cắt chữ hay đè đường nối |
| Độ rộng khi in / Printed widths | Tối đa `16,0 cm` (vừa khít vùng văn bản A4 lề trái `3,0 cm` / phải `2,0 cm`); logo mục công nghệ giữ `2,7 cm`–`7,5 cm` theo tỷ lệ gốc |
| Màu và nghĩa của từng màu / Each color and its meaning | UML Use Case & Tuần tự: xanh da trời nhạt (`#78C9F2` / `#8FD5F7`) cho khung hệ thống, tác nhân và khối kích hoạt; Sơ đồ kiến trúc/CI: xanh dương (`#1E4E8C`) là dịch vụ/API, đỏ (`#B91C1C`) là RabbitMQ/Redis/DLQ, xanh lá (`#166534`) là dịch vụ bên thứ ba/consumer, vàng hổ phách (`#B45309`) là outbox/inbox/báo cáo |
| Ký hiệu / Notation | UML 2.5 chuẩn; quan hệ mở rộng/bao gồm ghi `«include»` và `«extend»`; mũi tên kế thừa chĩa từ lớp/tác nhân con về cha |
| Tên loại hình trong chú thích / Name of each kind in captions | Thống nhất dùng `Biểu đồ` cho toàn bộ sơ đồ UML/ERD (`Biểu đồ use case`, `Biểu đồ tuần tự`, `Biểu đồ lớp thực thể`, `Biểu đồ ERD`) và `Sơ đồ` cho kiến trúc/luồng triển khai; chú thích hình đặt **dưới hình**, chú thích bảng đặt **trên bảng**, phân cách bằng dấu chấm (`.`) |
| Nơi để mã nguồn hình, lệnh dựng lại / Where sources live, rebuild command | Mã nguồn dựng hình: `docs/diagrams/render_thesis_figures.py`; ảnh xuất: `docs/images/thesis/`; lệnh dựng lại: `python docs/diagrams/render_thesis_figures.py` |
