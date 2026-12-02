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
| Đồng bộ cấu hình bán vé | `cinema-worker` / `sales_publications` / `cinema_operations` | Cinema gọi Booking đồng bộ qua HTTP để đóng bán, kiểm tra lượt giữ ghế và đơn, rồi công bố phiên bản cấu hình (`#117`) |
| Xác nhận cấu hình bán vé (`showtimes.sales_acknowledged`) | Trạng thái tác vụ công bố | Cờ xác nhận Booking đã nhận `SalesSnapshot` của `sales_version` hiện tại (`#117`) |
