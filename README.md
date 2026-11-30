# Cinema Booking

**Đặt vé xem phim, từ chọn suất chiếu đến nhận vé qua email.**

Giao diện React kết nối qua API Gateway với 9 microservice FastAPI. Mỗi service sở hữu cơ sở dữ liệu PostgreSQL riêng.

**[Chạy dự án](RUNNING.md)** · [Đặt vé](#đặt-vé) · [Kiến trúc](#kiến-trúc) · [Mã nguồn](#mã-nguồn)

![Giao diện Cinema Booking với sơ đồ ghế, ghế VIP A3 đang được giữ và giá vé minh họa.](docs/images/booking-seat.webp)

## Đặt vé

1. **Chọn suất và giữ ghế.** Chọn rạp, suất chiếu và ghế trên sơ đồ. Lượt giữ ghế có thời hạn.
2. **Tạo đơn và thanh toán.** Booking lưu giá vé và đồ ăn khi tạo đơn. Payment xác minh giao dịch VNPay rồi phát sự kiện qua RabbitMQ.
3. **Nhận vé.** Booking cấp vé khi lượt giữ ghế còn hợp lệ. Notification gửi email xác nhận.

<details>
<summary>Sơ đồ thanh toán và cấp vé</summary>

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

[Thiết kế đối soát giao dịch trùng hoặc đến muộn](docs/adr/0010-payment-saga.md)

</details>

## Kiến trúc

Gateway định tuyến HTTP đến 8 service. RabbitMQ chuyển sự kiện nội bộ, bao gồm yêu cầu gửi email đến Notification.

<details>
<summary>Sơ đồ Gateway và RabbitMQ</summary>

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

</details>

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

- **Xác thực.** Identity cấp access token, xoay vòng refresh token qua cookie `HttpOnly` và kiểm tra phiên cùng quyền hiện hành. [Thiết kế phiên đăng nhập](docs/adr/0006-identity-tokens-and-session-store.md)
- **Mở bán suất chiếu.** Cinema công bố phiên bản mở bán và chờ Booking xác nhận trước khi cho đặt ghế. [Thiết kế mở bán](docs/adr/0008-cinema-versioned-sales-gate.md)

## AI và báo cáo

- **Phân tích cảm xúc.** Review lưu đánh giá và kiểm duyệt. Khi bật suy luận, worker đọc mô hình đã duyệt ở chế độ chỉ đọc rồi cập nhật nhãn cảm xúc theo phiên bản đánh giá. Compose mặc định tắt suy luận. [Thiết kế Review và AI](docs/AI_ARCHITECTURE.md#huấn-luyện-và-suy-luận-cảm-xúc)
- **Trợ lý AI.** Trợ lý tra lịch, giá và ghế qua API của service phụ trách. RAG truy xuất tài liệu đã duyệt để trả lời kèm nguồn. Neo4j và mô hình sinh câu trả lời cần cấu hình riêng. Người dùng có thể yêu cầu giữ ghế trong chat, xác nhận tạo đơn trên giao diện rồi sang trang thanh toán. [Thiết kế trợ lý và RAG](docs/AI_ARCHITECTURE.md#rag-kết-nối-knowledge-base)
- **Báo cáo.** Reporting nhận sự kiện từ Catalog, Cinema, Booking, Payment và Review để cập nhật dữ liệu tổng hợp. Báo cáo hiển thị mốc dữ liệu và cảnh báo khi dữ liệu nguồn bị chậm. [Thiết kế dữ liệu báo cáo](docs/adr/0011-reporting-owned-projection.md)

## Mã nguồn

- **Giao diện và gateway** — [`apps/web/`](apps/web), [`gateway/`](gateway)
- **Service nghiệp vụ** — [`services/`](services)
- **Hợp đồng và thư viện dùng chung** — [`contracts/`](contracts), [`packages/python-platform/`](packages/python-platform)
- **Pipeline AI/ML** — [`pipelines/knowledge/`](pipelines/knowledge), [`pipelines/ml/`](pipelines/ml)
- **Hạ tầng và kiểm thử** — [`compose.yml`](compose.yml), [`infra/`](infra), [`scripts/`](scripts), [`tests/`](tests)

[Cấu trúc chi tiết và ranh giới service](PROJECT_STRUCTURE_MICROSERVICES.md) · [Tài liệu kỹ thuật](docs)
