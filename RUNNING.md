# Cài đặt, chạy và kiểm thử

Xem [tổng quan kiến trúc và luồng nghiệp vụ](README.md) của Cinema Booking.

## Chạy local

Cần Docker Compose v2 và Python 3.11 trên máy host để chạy các script chuẩn bị và kiểm tra runtime. Cài Node 22 nếu phát triển hoặc kiểm thử web ngoài container. Chạy các lệnh sau từ gốc repo.

```powershell
python scripts/dev/prepare_messaging.py
# Điền các cấu hình riêng trong .env.microservices, không commit file này.
docker compose --env-file .env.microservices -f compose.yml build
```

**Lần chạy đầu:** Làm theo thứ tự trong [runbook khởi tạo mới](docs/runbooks/final-runtime.md#khởi-tạo-mới) để migrate các database, bootstrap Reporting và bật quyền ghi. Chỉ bật Reporting consumer sau khi bootstrap hoàn tất.

**Môi trường đã chuyển đổi hoặc bootstrap xong:** Khởi động và kiểm tra runtime.

```powershell
docker compose --env-file .env.microservices -f compose.yml up -d
python scripts/dev/audit_runtime.py
```

| Địa chỉ local | Mục đích |
| --- | --- |
| http://127.0.0.1:5173 | Web |
| http://127.0.0.1:8080/api | API qua gateway |
| http://127.0.0.1:8080/health/ready | Readiness các service lõi |
| http://127.0.0.1:8025 | Mailpit cho email local |
| 127.0.0.1:8081–8089 | Notification, AI, Review, Identity, Catalog, Cinema, Booking, Payment, Reporting |

Database mới không có tài khoản, phim hay ghế mẫu. Tạo dữ liệu qua quy trình quản trị của service phụ trách. Với môi trường chuyển đổi còn giữ archive, tránh `--remove-orphans` và `down -v` để giữ các tài nguyên cũ.

## Cài đặt AI và mô hình

- **AI trên máy mới.** Làm theo [hướng dẫn Docker CPU/GPU, tải model và dữ liệu](docs/AI_PORTABLE_SETUP.md). Cấu hình riêng, cache model và database có thể tạo lại trên máy mới. Quy trình gán nhãn và chấm thủ công ở [AI human review](docs/AI_HUMAN_REVIEW.md).
- **Knowledge Base.** PDF và dữ liệu trích xuất dùng chung có trong Git. Chạy `python scripts/ai/restore_knowledge.py` rồi làm theo [hướng dẫn khôi phục và nạp KB](pipelines/knowledge/README.md).
- **Đồ thị tri thức.** Xem [hướng dẫn chạy và kiểm chứng Neo4j](docs/AI_GRAPH_DEMO.md) với overlay `compose.ai-graph.yml`. Tài liệu cũng có [demo so sánh hai mô hình cảm xúc](docs/AI_GRAPH_DEMO.md#demo-so-sánh-hai-mô-hình-cảm-xúc).
- **Mô hình cảm xúc.** Hai mô hình LR và ViSoBERT đã huấn luyện được chia sẻ bằng Git LFS. Chạy `git lfs pull`, sau đó chạy `python scripts/ai/check_sentiment_models.py`. Xem [hướng dẫn tải và kích hoạt mô hình](pipelines/models/sentiment-demo/README.md).

## Kiểm thử

Chạy bộ kiểm thử service và smoke test của worker suy luận từ gốc repo.

```powershell
python scripts/dev/prepare_messaging.py --test
docker compose -p cinema-migration-tests -f infra/compose/compose.migration-tests.yml run --build --rm service-tests
docker compose -p cinema-migration-tests -f infra/compose/compose.migration-tests.yml --profile verification run --build --rm review-inference-smoke
docker compose -p cinema-migration-tests -f infra/compose/compose.migration-tests.yml down
```

Chạy kiểm thử, lint và build web.

```powershell
cd apps/web
npm ci
npm test
npm run lint
npm run build
```

Benchmark M10 chạy riêng để CI ổn định giữa các máy. Chạy `python -m pytest services/reporting-service/tests/benchmark_m10.py -q -s` trong test runner đã cài các service và cấu hình database cùng broker test. Xem tải, ngưỡng và bằng chứng trong [báo cáo M10](docs/migration/reporting-phase.md).

VNPay thật, SMTP production và mô hình đã đánh giá cần cấu hình theo môi trường triển khai. M10 không phát sinh giao dịch tiền thật, tự huấn luyện hoặc tự đưa mô hình vào vận hành. Khi tắt mô hình cảm xúc, Review để đánh giá ở trạng thái chưa có kết quả phân tích tương ứng.

## Vận hành và lịch sử chuyển đổi

- [Runbook runtime](docs/runbooks/final-runtime.md) — khởi tạo, giám sát và phục hồi.
- [Cấu trúc microservices](PROJECT_STRUCTURE_MICROSERVICES.md) — ranh giới service và các luồng chính.
- [Kế hoạch chuyển đổi M1–M10](MICROSERVICES_MIGRATION_PLAN.md) — các mốc chuyển đổi và tiêu chí kiểm chứng.
- [OpenAPI monolith](contracts/openapi/monolith.v1.json) và [kết quả dọn source](docs/migration/backend-removal.md) — hợp đồng lịch sử và bằng chứng chuyển test/CI sang các package service cùng fixture SQL độc lập.
