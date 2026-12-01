# Payment boundary v1

> **Ghi chú phiên bản:** Đã cập nhật theo thiết kế mục tiêu **#119** (hợp nhất về 1 bảng `payments` duy nhất, bỏ `payment_checkouts`, `payment_fulfillments`, `provider_results`, `payment_reconciliation` và `/admin/payment-reconciliation`; code đang được triển khai từ bản M10).

Payment owns a single PostgreSQL business table `payments` plus standard outbox/inbox messaging tables (`#119`). Runtime has no Booking DB URL, Booking ORM import, cross-database FK, or seat/ticket write.

## Consolidated `payments` ledger (`#119`)

- Each `payments` row stores the order/checkout snapshot needed for verification (`booking_id`, `booking_version`, `user_id`, `amount`, `currency`, `deadline`, `digest`), provider transaction details (`provider`, `merchant_ref`, `transaction_ref`, `status IN ('PENDING','PAID','FAILED','CANCELLED')`, `paid_at`), and fulfillment outcome (`outcome IN ('PENDING','CONFIRMED','REJECTED')`, `fulfillment_reason`).
- `GET Booking /internal/v1/checkouts/{booking_id}` (or `CheckoutCreated.v1` event) provides server-derived checkout facts (`booking_id`, `booking_version`, `amount`, `currency`, `deadline`, `user_id`) so client amounts never determine payment value.

## VNPay & Saga flow

- Public routes `/payment/vnpay-url`, GET/POST `vnpay-return`, GET/POST `vnpay-ipn`, and `/payment/status/{booking_id}` validate VNPay HMAC-SHA512 signatures, `merchant_ref` (`vnp_TxnRef`), and integer provider amounts.
- Invalid signatures produce no state change. Valid signed callbacks update `payments` (`status = 'PAID'`, `paid_at`, `transaction_ref`, `outcome = 'PENDING'`) and emit `PaymentCaptured.v1` in one PostgreSQL transaction (`PAID` never reverts to `FAILED`/`CANCELLED`).
- Booking consumes `PaymentCaptured.v1` from `booking.payment.v1`, confirms seats/tickets, and emits `PaymentBookingResult.v1` to `payment.booking.v1`.
- Payment updates `payments.outcome` (`CONFIRMED` or `REJECTED`) and `fulfillment_reason` upon receiving `PaymentBookingResult.v1`.
