# Cinema Booking

Cinema Booking là hệ thống đặt vé xem phim, từ tra suất chiếu và chọn ghế đến thanh toán VNPay và nhận vé. Giao diện React gọi API Gateway, phía sau là **9 microservice FastAPI**.

**[Cài đặt, chạy và kiểm thử](RUNNING.md)**

## Kiến trúc

Mỗi service sở hữu một cơ sở dữ liệu PostgreSQL riêng. Gateway định tuyến HTTP đến 8 service. Notification nhận sự kiện nội bộ qua RabbitMQ.

```mermaid
---
config:
  flowchart:
    rankSpacing: 28
    padding: 10
---
flowchart TD
    accTitle: Kiến trúc Cinema Booking
    accDescr: Web gọi API Gateway để truy cập các service. Các service phát và nhận sự kiện qua RabbitMQ.
    Web["Web · React"] --> Gateway["API Gateway"]
    Gateway -->|HTTP| Owners["8 service qua Gateway"]
    Owners -->|"Phát sự kiện"| Broker["RabbitMQ"]
    Broker -->|"Phân phối sự kiện"| Consumers["Booking · Payment<br/>Notification · Reporting"]
```

| Service | Dữ liệu và trách nhiệm |
| --- | --- |
| [Identity](services/identity-service) | Tài khoản, phiên đăng nhập, vai trò và quyền. |
| [Catalog](services/catalog-service) | Phim, thực đơn và báo giá đồ ăn. |
| [Cinema](services/cinema-service) | Rạp, phòng chiếu, sơ đồ ghế, lịch chiếu và mở bán. |
| [Booking](services/booking-service) | Giữ ghế, chốt giá đơn, cấp vé và check-in. |
| [Payment](services/payment-service) | Giao dịch VNPay, bằng chứng thanh toán và đối soát. |
| [Notification](services/notification-service) | Hàng đợi gửi email và kết quả gửi. |
| [Review](services/review-service) | Đánh giá phim, kiểm duyệt và kết quả phân tích cảm xúc. |
| [AI](services/ai-service) | Hội thoại, kho tri thức và công cụ tra cứu, hỗ trợ đặt vé. |
| [Reporting](services/reporting-service) | Dữ liệu tổng hợp và báo cáo quản trị. |

## Luồng nghiệp vụ

### Đặt vé và thanh toán

Booking giữ ghế có thời hạn và lưu giá vé, giá đồ ăn tại thời điểm tạo đơn. Payment xác minh kết quả VNPay rồi phát sự kiện qua RabbitMQ. Booking cấp vé nếu lượt giữ ghế còn hợp lệ. Giao dịch trùng hoặc đến muộn được xử lý theo [luồng đối soát thanh toán](docs/adr/0010-payment-saga.md).

```mermaid
---
config:
  flowchart:
    rankSpacing: 28
    padding: 10
---
flowchart TD
    accTitle: Luồng đặt vé và thanh toán VNPay
    accDescr: Khách chọn suất và giữ ghế. Sau khi Payment xác minh giao dịch VNPay, Booking cấp vé và Notification gửi email.
    Selection["Chọn suất và ghế"] --> Hold["Booking giữ ghế<br/>và chốt giá đơn"]
    Hold --> VNPay["Thanh toán qua VNPay"]
    VNPay --> Capture["Payment xác minh<br/>giao dịch"]
    Capture -->|"PaymentCaptured.v1"| Ticket["Booking xác nhận<br/>và cấp vé"]
    Ticket -->|"Yêu cầu gửi email"| Email["Notification gửi email"]
```

### Các luồng khác

- **Xác thực.** Identity cấp access token, xoay vòng refresh token qua cookie `HttpOnly` và kiểm tra phiên cùng quyền hiện hành. [Thiết kế phiên đăng nhập](docs/adr/0006-identity-tokens-and-session-store.md)
- **Mở bán suất chiếu.** Cinema công bố phiên bản mở bán và chờ Booking xác nhận trước khi cho đặt ghế. [Thiết kế mở bán](docs/adr/0008-cinema-versioned-sales-gate.md)
- **Phân tích cảm xúc.** Review lưu đánh giá và kiểm duyệt. Khi bật suy luận, worker đọc mô hình đã duyệt ở chế độ chỉ đọc rồi cập nhật nhãn cảm xúc theo phiên bản đánh giá. Compose mặc định tắt suy luận. [Thiết kế Review và AI](docs/AI_ARCHITECTURE.md#huấn-luyện-và-suy-luận-cảm-xúc)
- **Trợ lý AI.** Trợ lý tra lịch, giá và ghế qua API của service phụ trách. RAG truy xuất tài liệu đã duyệt để trả lời kèm nguồn. Neo4j và mô hình sinh câu trả lời cần cấu hình riêng. Người dùng có thể yêu cầu giữ ghế trong chat, xác nhận tạo đơn trên giao diện rồi sang trang thanh toán. [Thiết kế trợ lý và RAG](docs/AI_ARCHITECTURE.md#rag-kết-nối-knowledge-base)
- **Báo cáo.** Reporting nhận sự kiện từ Catalog, Cinema, Booking, Payment và Review để cập nhật dữ liệu tổng hợp. Báo cáo hiển thị mốc dữ liệu và cảnh báo khi dữ liệu nguồn bị chậm. [Thiết kế dữ liệu báo cáo](docs/adr/0011-reporting-owned-projection.md)

## Cấu trúc mã nguồn

- **Giao diện và gateway** — [`apps/web/`](apps/web), [`gateway/`](gateway)
- **Service nghiệp vụ** — [`services/`](services)
- **Hợp đồng và thư viện dùng chung** — [`contracts/`](contracts), [`packages/python-platform/`](packages/python-platform)
- **Pipeline AI/ML** — [`pipelines/knowledge/`](pipelines/knowledge), [`pipelines/ml/`](pipelines/ml)
- **Hạ tầng và kiểm thử** — [`compose.yml`](compose.yml), [`infra/`](infra), [`scripts/`](scripts), [`tests/`](tests)

[Cấu trúc chi tiết và ranh giới service](PROJECT_STRUCTURE_MICROSERVICES.md) · [Tài liệu kỹ thuật](docs)
