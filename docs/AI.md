# Hệ thống AI: Chatbot RAG/Graph & Phân tích cảm xúc

Xem thêm: [Tổng quan](../README.md) · [Chạy & vận hành](../RUNNING.md) · [Kiến trúc & hợp đồng](ARCHITECTURE.md)

## 1. Kiến trúc tổng thể

```mermaid
flowchart LR
  Web[apps/web] --> GW[Gateway]
  GW --> AI[AI Service :8082]
  GW --> Review[Review Service :8083]
  AI --> Owners[Identity / Catalog / Cinema / Booking / Review HTTP]
  AI --> LLM[Responses API qua HTTPS]
  AI --> AIDB[(AI PostgreSQL)]
  AI --> AIRedis[(AI Redis)]
  AI -.-> Neo4j[(Neo4j Graph tùy chọn)]
  Review --> ReviewDB[(Review PostgreSQL)]
  Worker[review-worker] --> ReviewDB
  Worker --> Artifact[Artifact cảm xúc read-only]
  ML[pipelines/ml offline] --> Artifact
```

- **AI Service (`services/ai-service/`):** Không có credential DB của service khác. Compose mặc định đặt `AI_LLM_PROVIDER=disabled`. Khi bật `openai`, AI gọi Responses API (`AI_LLM_BASE_URL`, mặc định `https://api.openai.com/v1`, `store=False`) với giới hạn 16 lượt đồng thời/worker (chờ tối đa 1,5s).
- **Trợ lý đặt vé & tra cứu:** Hỗ trợ Rule + LLM Planner / Function Calling giới hạn tối đa 3 bước chỉ đọc (`search_films`, `get_showtimes`, `get_positive_films`, `get_ticket_prices`, `get_seat_availability`). Dữ liệu động (suất, giá, ghế) luôn lấy trực tiếp từ owner API. Các thao tác đặt vé trong chat (`POST /ai/booking/hold`, `/release`, `/checkout`, cần `AI_WRITES_ENABLED=true` và `Idempotency-Key`) chỉ được kích hoạt khi người dùng bấm xác nhận trên UI (`ChatBooking.jsx`); LLM không tự giữ ghế hay thanh toán.
- **RAG & Knowledge Base:** Lưu tài liệu/chunk trong PostgreSQL (`ai_documents`, `ai_chunks`, mặc định chunk 1.200 ký tự, không overlap) kèm chỉ mục lexical hash 256 chiều; hỗ trợ BM25, dense E5 (embedding cache RAM), hybrid RRF (k=60), reranker và mở rộng bằng Neo4j Knowledge Graph. Truy vấn luôn lọc theo scope (`policy` / `film_education`), `approved=true` và `effective_at`. Sinh câu trả lời áp dụng `grounding.covers_specifics` và `support_spans` (chọn ID đoạn nguồn hợp lệ, tối đa 2 câu, ánh xạ về citation chunk + số trang PDF `#page=N`); thiếu căn cứ phải từ chối, không bịa chính sách hay số liệu.
- **Phân tích cảm xúc (`services/review-service/`):** Huấn luyện hoàn toàn offline tại `pipelines/ml/`. `review-worker` poll hàng đợi trong `review-db` (`FOR UPDATE SKIP LOCKED` + lease), nạp artifact đã duyệt ở chế độ read-only. Chuỗi suy luận 2 tầng: chạy model chính (TF-IDF + Logistic Regression) trước; nếu `max(scores) < REVIEW_SENTIMENT_REVIEW_THRESHOLD` (mặc định `0.65`) và có model fallback (ViSoBERT), worker gọi fallback với `reject_truncation=True` và chỉ thay kết quả khi `max(fallback_scores) > max(scores)`. Không còn luật heuristic ghi đè nhãn.

## 2. Chạy trên máy mới (Chatbot, KB, Graph, Sentiment)

### Profile Chatbot nhẹ (`compose.ai-local.yml`)

Profile này chạy Identity, Catalog, Cinema, Booking, Review, AI, Gateway và Web (không bật Payment/Reporting/Notification), dùng project mặc định `cinema-ai-demo`:

```powershell
python scripts/ai/local_stack.py prepare
# Sửa .env.microservices: đặt AI_LLM_PROVIDER=openai và AI_OPENAI_API_KEY (hoặc disabled)
python scripts/ai/local_stack.py up
python scripts/ai/local_stack.py status
```

Trên DB mới rỗng, tạo admin và dữ liệu demo (được gắn nhãn `DEMO`, không tạo giao dịch tiền thật):

```powershell
python scripts/ai/local_stack.py admin
python scripts/ai/local_stack.py references
python scripts/ai/local_stack.py demo
```

Dừng mà vẫn giữ volume: `python scripts/ai/local_stack.py stop`. Trên môi trường local đã cấu hình sẵn `.env.microservices` và volume owner, có thể khởi động nhanh bằng `& scripts/ai/start_chat.ps1` (thêm `-Build` khi vừa sửa code).

### Knowledge Base dùng chung (`pipelines/knowledge/`)

PDF gốc và 3 tài liệu đã trích xuất (ở trạng thái `approved=false`) được lưu trong `pipelines/knowledge/snapshot/` (kiểm tra SHA-256 theo `snapshot/manifest.json`):
- `exploring-movie-construction.pdf` — Open SUNY Textbooks, 2017 (CC BY-NC-SA 4.0), 84 khối trích xuất giữ số trang.
- `cinematography-summary.md` — tóm tắt tiếng Việt từ Wikibooks oldid `3335736` (CC BY-SA 4.0), 3 khối.
- `booking-guide.md` — hướng dẫn đặt vé do dự án biên soạn (`draft-2-20261120`), 10 khối, chờ người phụ trách duyệt chính sách.

Khôi phục ra `.local/knowledge/` và nạp vào `ai-service`:

```powershell
python scripts/ai/restore_knowledge.py --check
python scripts/ai/restore_knowledge.py

$kbCompose = @('--project-name', 'cinema-ai-demo', '--env-file', '.env.microservices', '-f', 'compose.yml', '-f', 'compose.ai-local.yml')
foreach ($kbName in @('film-book.json', 'cinematography-summary.json', 'booking-guide.json')) {
    docker compose @kbCompose cp ".local/knowledge/$kbName" "ai-service:/tmp/$kbName"
    docker compose @kbCompose exec -T ai-service python -m ai_service.import_knowledge "/tmp/$kbName"
}
```

Sau khi nạp, đăng nhập tài khoản có quyền `knowledge.manage` tại `/admin/documents` để kiểm tra và công bố từng tài liệu (nhập bản nháp không tự duyệt). Khi cập nhật phiên bản mới của tài liệu đã có, dùng `--revision-of <document-id>` thay vì nhập mới.

### Đồ thị tri thức Neo4j

Khởi động Neo4j và nạp bản đồ thị từ curation `pipelines/knowledge/graph-curation.v1.json`:

```powershell
$py = '.local/ai-venv/Scripts/python.exe'
$graphCompose = @('--env-file', '.env.microservices', '-p', 'cinema-graph-demo', '-f', 'compose.yml', '-f', 'compose.ai-graph.yml')
docker compose @graphCompose up -d --wait neo4j

$env:AI_GRAPH_URI = 'bolt://127.0.0.1:17687'
$documents = @('--document', '.local/knowledge/film-book.json', '--document', '.local/knowledge/cinematography-summary.json', '--document', '.local/knowledge/booking-guide.json')
$build = & $py scripts/ai/build_knowledge_graph.py --curation pipelines/knowledge/graph-curation.v1.json @documents --output .local/knowledge/graph/demo.cypher --load
$env:AI_GRAPH_RELEASE_ID = ($build | ConvertFrom-Json).release_id
```

Để gắn vào runtime AI Service, thêm `-f compose.ai-graph.yml` cùng `AI_GRAPH_PASSWORD` và `AI_GRAPH_RELEASE_ID`. Neo4j Browser tại `http://localhost:17474`. Smoke test: `scripts/ai/smoke_knowledge_graph.py` và `scripts/ai/evaluate_rag.py --pilot --strategies bm25 bm25+graph`.

### Hai mô hình cảm xúc phim dùng chung (Git LFS)

Thư mục `pipelines/models/sentiment-demo/` chia sẻ 2 artifact demo (~395 MB, `production_promoted=false`):
- `lr` (`lr-film-silver:s42:70c1e91b846e`): TF-IDF + Logistic Regression (`model.joblib`).
- `visobert` (`visobert-film-silver:s42:70c1e91b846e`): fine-tune từ `uitnlp/visobert` (xem ghi nhận tác giả & điều kiện nghiên cứu tại [`pipelines/models/sentiment-demo/NOTICE.md`](../pipelines/models/sentiment-demo/NOTICE.md)).

Tải, kiểm tra SHA-256 và bật trên Review Service:

```powershell
git lfs install
git lfs pull
python scripts/ai/check_sentiment_models.py

docker compose --env-file .env.microservices -p backend -f compose.yml -f compose.ai-sentiment-demo.yml up -d --no-deps --build --wait review-service review-worker
```

Kiểm tra nhanh trên CPU không cần Docker (cài `torch==2.10.0`, `scikit-learn==1.9.0`, `joblib==1.5.3`, `transformers==4.57.1`): `python scripts/ai/check_sentiment_models.py --smoke`.

## 3. Nghiên cứu ML, dữ liệu và quy trình gán nhãn

### Thiết lập môi trường nghiên cứu offline

```powershell
python scripts/ai/bootstrap_research.py --device cpu   # hoặc --device cu128 cho GPU NVIDIA
.venv-ai-research\Scripts\Activate.ps1
$env:PYTHONPATH = "$(Get-Location);$(Join-Path (Get-Location) 'pipelines')"
```

PhoBERT yêu cầu Java 17 và VnCoreNLP (`python scripts/ai/prepare_segmenter.py --include-java`). Lệnh tải nguồn và huấn luyện mẫu:

```powershell
python scripts/ai/fetch_knowledge_sources.py
python scripts/ai/fetch_uts2017.py
python -m ml.benchmark train --config pipelines/configs/ai_research.advisor-v3.json --dataset uts2017-bank --model visobert --output pipelines/ml/runs/my-bank-baseline
```

### Nguồn dữ liệu thực nghiệm (4 corpus tiếng Việt)

| Bộ dữ liệu | Miền & số lớp | Ghi chú nguồn & giới hạn |
| --- | --- | --- |
| **UTS2017 Bank** | Ngân hàng, 3 lớp | Apache 2.0; đa miền, không chứng minh độ chính xác miền phim. |
| **UIT-ViSFD (GENERAL)** | Smartphone, 3 lớp | Pin commit `4b11ec2e`, chỉ giữ aspect GENERAL (4.852 train / 688 val / 1.381 test), dùng cho nghiên cứu. |
| **Shopee VN Reviews** | Thương mại điện tử, 2 lớp | Apache 2.0 (9.599 dòng gốc); thực nghiệm nhị phân riêng, không gộp vào bảng 3 lớp. |
| **Phim silver (ViMovieABSA)** | Bình luận phim, 3 lớp | CC BY 4.0 (commit `2ceae3b1`); 426 nhãn AI silver train / 36 val / 100 pilot người chấm — chưa phải tập gold độc lập. |

### Gán nhãn & chấm RAG bởi con người

- **Double-blind review phim:** chuẩn bị batch bằng `python -m ml.blind_annotation prepare`, mở UI gán nhãn bằng `scripts/ai/start_annotation.ps1 -Pass A|B` (cổng `8767`/`8768`), đối chiếu và tính Cohen κ trước phân xử bằng `python -m ml.blind_annotation reconcile`. Dữ liệu raw review và nhãn cá nhân luôn nằm trong `.local/` (gitignored), không commit lên Git.
- **Chấm RAG thủ công:** chạy `scripts/ai/benchmark_rag_answers.py` để sinh `human-review.csv` kèm trace/checksum, người chấm điền điểm 0–2 cho 4 tiêu chí (`correctness`, `groundedness`, `citation`, `refusal`), sau đó tổng hợp bằng `scripts/ai/score_rag_human_review.py`.

## 4. Kết quả đã đo và giới hạn hiện hành

- **So sánh 4 dataset tiếng Việt (24/24 lượt, 5 Transformer + LR × seed 42):** xem bảng số liệu đầy đủ, khoảng tin cậy Bootstrap 95% CI và bằng chứng SHA-256 tại [`docs/reports/AI_GVHD_4_DATASET_2026-11-04.md`](reports/AI_GVHD_4_DATASET_2026-11-04.md) và thư mục [`docs/reports/evidence/`](reports/evidence/).
- **Pilot cảm xúc phim (100 câu người chấm mù):** Qwen đạt Macro-F1 `0,5843`; ViSoBERT silver đạt `0,5636`. Hai artifact chia sẻ chỉ ở mức demo, chưa mở final test và chưa promote production.
- **Pilot truy xuất RAG (24 câu phát triển):** ghép `bm25+graph` cải thiện Recall@3 từ `0,786` lên `0,857` và MRR@3 từ `0,702` lên `0,726` (trung vị độ trễ 12,1 → 33,7 ms); sau khi ràng buộc danh sách mã đoạn hợp lệ trong schema, cả 24/24 ca chạy xong và từ chối đủ các ca thiếu căn cứ.
- **Việc còn cần con người xác nhận trước khi dùng production:**
  1. Duyệt và công bố tài liệu KB tại `/admin/documents`, bổ sung quy định chính thức về hoàn tiền / đổi hủy vé / thời hạn giữ ghế.
  2. Xây dựng tập gold đánh giá RAG độc lập do người chấm duyệt (tách khỏi bộ câu hỏi phát triển do AI soạn).
  3. Hoàn thiện tập dữ liệu bình luận phim được gán nhãn chuẩn hai người độc lập trước khi duyệt model cảm xúc vào production.
  4. Lưu ý số liệu 4-dataset mới đo ở 1 seed (`seed = 42`); bảng Macro-F1 đo từng model đơn lẻ, chưa đo end-to-end chuỗi fallback LR → ViSoBERT.
