# Thuật ngữ / Terms

Mỗi khái niệm một cách gọi, dùng thống nhất trong văn bản, bảng và nhãn hình. Thêm dòng khi đặt tên cho một khái niệm mới; sinh viên quyết định tên dùng.
One name per concept, used the same way in the text, tables and figure labels. Add a row when a new concept is named; the student decides which name to use.

| Dùng / Use | Không dùng / Avoid | Nghĩa, ghi chú / Meaning, note |
|---|---|---|
| `booking-service` | Backend Booking / monolith | Microservice quản lý đơn đặt vé, vé, đồ ăn theo đơn và trạng thái ghế |
| `catalog-service` | Catalog legacy | Microservice quản lý phim, thể loại, định dạng, đồ ăn và combo |
| `cinema-service` | Cinema legacy | Microservice quản lý rạp, loại phòng (`RoomType`), phòng chiếu, loại ghế, ghế vật lý và suất chiếu |
| `payment-service` | Payment legacy | Microservice xử lý giao dịch VNPay trên một bảng `payments` duy nhất (`#119`) |
| `RoomType` (`room_types`) | Trường text `room_type` rời | Thực thể loại phòng chiếu độc lập (`#113`) |
| `Ticket` (`tickets`) | `BookingDetail` (`booking_details`) | Vé kiểm soát vào rạp đã gộp thông tin ghế và giá chốt từ chi tiết đơn (`#114`) |
| `SeatStatus` (`seat_status`) | `Reservation` / `SalesGate` / `HOLD` trên DB | Trạng thái ghế bền vững trong PostgreSQL (`AVAILABLE \| BOOKED` + optimistic lock `version`, `#115`) |
| Giữ ghế tạm trên Redis (`booking-redis`) | Giữ ghế `HOLD` trong PostgreSQL | Cơ chế giữ ghế 10 phút dùng Redis TTL và Lua script nguyên tử (`#115`) |
| Đọc cấu hình bán vé hiện hành (`SalesRead`) | Sales publication / ACK / epoch | Booking và AI đọc Cinema qua HTTP; Booking lưu snapshot lịch sử trên đơn/vé (`#118`) |
| Digest cấu hình | `sales_version` | SHA-256 JSON canonical của cấu hình, giá hai số thập phân, ghế theo ID, không chứa `is_open` |
