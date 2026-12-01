# Payment Service

> **Ghi chú phiên bản:** Đã cập nhật theo thiết kế mục tiêu **#119** (hợp nhất về 1 bảng nghiệp vụ `payments` duy nhất; bỏ `payment_checkouts`, `payment_fulfillments`, `provider_results`, `payment_reconciliation` và `/admin/payment-reconciliation`; code đang được triển khai từ bản M10).

Own PostgreSQL, API `8088`, inbox consumer và outbox relay. API xác minh chữ ký VNPay HMAC-SHA512 và đối chiếu thông tin checkout từ `booking-service`. Booking chịu trách nhiệm xác nhận `SeatStatus` và phát hành `Ticket` sau khi nhận `PaymentCaptured.v1`.

- Một bảng `payments` duy nhất lưu snapshot checkout (`booking_id`, `booking_version`, `user_id`, `amount`, `currency`, `deadline`), thông tin giao dịch VNPay (`provider`, `merchant_ref`, `transaction_ref`, `status`, `paid_at`) và kết quả fulfillment từ Booking (`outcome`, `fulfillment_reason`).

Chạy theo root `compose.yml` và [final runtime runbook](../../docs/runbooks/final-runtime.md). Kiểm tra cô lập:

```powershell
python scripts/dev/prepare_messaging.py --test
docker compose -p cinema-migration-tests -f infra/compose/compose.migration-tests.yml run --build --rm service-tests
```

[Contract](../../contracts/internal/payment.v1.md), [ADR 0010 (Superseded)](../../docs/adr/0010-payment-saga.md), [local evidence M9](../../docs/migration/payment-phase.md).
