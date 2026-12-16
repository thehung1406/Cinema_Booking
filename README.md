# Cinema Booking

> **Ghi chú phiên bản:** Kiến trúc dưới đây phản ánh mô hình **8 microservice / 29 thực thể nghiệp vụ chính (`#113`–`#120`)**.

**Đặt vé xem phim, từ chọn suất chiếu đến nhận vé qua email.**

Giao diện React kết nối qua API Gateway với 8 microservice FastAPI. Mỗi service sở hữu cơ sở dữ liệu PostgreSQL riêng.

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

[Cơ chế chống trùng ghế (#115)](docs/co-che-tranh-trung-lap-ghe.md) · [Ranh giới Payment (#119)](contracts/internal/payment.v1.md)

</details>

## Kiến trúc

Gateway định tuyến HTTP đến 7 service (Notification xử lý email riêng). RabbitMQ chuyển sự kiện nội bộ, bao gồm yêu cầu gửi email đến Notification.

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
    Gateway -->|HTTP| Owners["7 service qua Gateway"]
    Owners -->|"Phát sự kiện"| Broker["RabbitMQ"]
    Broker -->|"Phân phối sự kiện"| Consumers["Booking · Payment<br/>Notification"]
```

</details>

| Service | Dữ liệu và trách nhiệm |
| --- | --- |
| [Identity](services/identity-service) | Tài khoản, phiên đăng nhập, vai trò và quyền. |
| [Catalog](services/catalog-service) | Phim, thể loại, định dạng và thực đơn đồ ăn (`#116` bỏ bảng phụ quote/binding). |
| [Cinema](services/cinema-service) | Rạp, loại phòng (`RoomType`), phòng chiếu, sơ đồ ghế và lịch chiếu (`#113`, `#117`). |
| [Booking](services/booking-service) | Giữ ghế tạm trên Redis (Lua), `SeatStatus` (`AVAILABLE\|BOOKED` + `version`), đơn, vé gộp chi tiết và check-in (`#114`, `#115`, `#118`). |
| [Payment](services/payment-service) | Giao dịch VNPay và fulfillment trên một bảng `payments` duy nhất (`#119`). |
| [Notification](services/notification-service) | Hàng đợi gửi email và kết quả gửi. |
| [Review](services/review-service) | Đánh giá phim, kiểm duyệt và kết quả phân tích cảm xúc. |
| [AI](services/ai-service) | Hội thoại, kho tri thức và công cụ tra cứu, hỗ trợ đặt vé. |

- **Xác thực.** Identity cấp access token, xoay vòng refresh token qua cookie `HttpOnly` và kiểm tra phiên cùng quyền hiện hành. [Thiết kế phiên đăng nhập](docs/adr/0006-identity-tokens-and-session-store.md)
- **Đọc cấu hình bán vé.** Booking và AI đọc suất/ghế/giá hiện hành từ Cinema qua HTTP. Cinema kiểm tra lượt giữ ghế và đơn trước khi sửa cấu hình; Booking đọc lại cấu hình sau Lua giữ ghế để phát hiện race. Đơn/vé lưu lịch sử bất biến trong bốn bảng nghiệp vụ (`#118`). [Hợp đồng Cinema → Booking](contracts/internal/cinema-sales.v1.md)

## AI và báo cáo

- **Phân tích cảm xúc.** Review lưu đánh giá và kiểm duyệt. Compose tự khởi động worker dùng Logistic Regression và gọi ViSoBERT khi độ tin cậy thấp. Cả hai là mô hình thử nghiệm. [Thiết kế Review và AI](docs/AI_ARCHITECTURE.md#huấn-luyện-và-suy-luận-cảm-xúc)
- **Trợ lý AI.** Trợ lý tra lịch, giá và ghế qua API của service phụ trách. RAG lưu vector E5 384 chiều trong PostgreSQL (`pgvector` HNSW), mặc định truy xuất `hybrid` (BM25 + pgvector RRF) kết hợp Neo4j và tự hạ cấp về BM25 khi `ai-embedding` gián đoạn. Compose tự khởi động Neo4j, `ai-embedding`, job `ai-vector-index` và bật mặc định LLM (`AI_LLM_PROVIDER=openai`, cần `AI_OPENAI_API_KEY`; đặt `disabled` nếu chỉ trích nguồn). Người dùng có thể yêu cầu giữ ghế trong chat, xác nhận tạo đơn trên giao diện rồi sang trang thanh toán. [Thiết kế trợ lý và RAG](docs/AI_ARCHITECTURE.md#rag-kết-nối-knowledge-base)
- **Báo cáo.** Gateway kiểm tra quyền `reports.view` qua Identity rồi tổng hợp đồng bộ `/admin/reports` và `/admin/reports.csv` từ Booking, Cinema, Catalog và Review (`#120`). [Runbook báo cáo](docs/runbooks/reporting.md)

## Mã nguồn

- **Giao diện và gateway** — [`apps/web/`](apps/web), [`gateway/`](gateway)
- **Service nghiệp vụ** — [`services/`](services)
- **Hợp đồng và thư viện dùng chung** — [`contracts/`](contracts), [`packages/python-platform/`](packages/python-platform)
- **Pipeline AI/ML** — [`pipelines/knowledge/`](pipelines/knowledge), [`pipelines/ml/`](pipelines/ml)
- **Hạ tầng và kiểm thử** — [`compose.yml`](compose.yml), [`infra/`](infra), [`scripts/`](scripts), [`tests/`](tests)

[Cấu trúc chi tiết và ranh giới service](PROJECT_STRUCTURE_MICROSERVICES.md) · [Tài liệu kỹ thuật](docs)
