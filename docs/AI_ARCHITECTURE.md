# Thiết kế AI và luồng bằng chứng

Cập nhật 04/11/2026. Phần này đóng góp vào các chương kiến trúc, cấu trúc/luồng và cài đặt của báo cáo chung. Dùng cùng [checklist](AI_GVHD_CHECKLIST.md), [plan](AI_FEATURE_PLAN.md) và [runbook](AI_RUNBOOK.md).

Hướng dẫn [chạy chatbot qua Docker](AI_PORTABLE_SETUP.md) dùng cấu hình API LLM của từng môi trường. Credential và volume theo từng project. Project mặc định `backend` dùng tên volume hiện có.

Trong generation hiện hành, `grounding.covers_specifics` loại bằng chứng thiếu năm/số/đơn vị cụ thể mà câu hỏi yêu cầu; `support_spans` chia text truy xuất thành các đoạn nguồn có ID. Model chọn ID đoạn và viết tối đa hai câu, code kiểm tra ID, dữ kiện cụ thể và câu lặp lại câu hỏi rồi ánh xạ về citation chunk gốc. Trace giữ nguyên request, response và câu nguồn do code lấy. Các kiểm tra này không chứng minh entailment/đúng nghĩa; chấm người vẫn bắt buộc. Policy trong luồng chat tiếp tục ưu tiên trích bằng chứng, không dùng model tự tạo chính sách. Replay generation có thể kiểm tra riêng cả scope policy và film education.

`rag.upsert_document` mặc định vẫn chunk 1.200 ký tự, overlap 0. Các tham số chunking bổ sung dùng cho replay ablation, có provenance vị trí ký tự tương ứng; API nhập KB không cho client tùy ý đổi cấu hình này. Kết quả phát triển và phiên bản cũ được giữ trong [snapshot](reports/evidence/2026-11-04/README.md).

## Ranh giới microservices

```mermaid
flowchart LR
  Web[Web apps/web] --> GW[Gateway]
  GW --> AI[AI Service]
  GW --> Review[Review Service]
  AI --> Identity[Identity API]
  AI --> Catalog[Catalog API]
  AI --> Cinema[Cinema API]
  AI --> Booking[Booking read API]
  AI --> Review
  AI --> LLM[Responses API qua HTTPS]
  AI --> E5[ai-embedding E5 CPU]
  Backfill[ai-vector-index] --> E5
  Backfill --> AIDB
  AI --> AIDB[(AI PostgreSQL + pgvector)]
  AI --> Cache[(AI Redis)]
  AI --> Graph[(Neo4j)]
  Review --> ReviewDB[(Review PostgreSQL)]
  Worker[Review worker] --> ReviewDB
  Worker --> Artifact[Mô hình cảm xúc thử nghiệm]
  Train[Offline ML pipelines] --> Artifact
```

AI không được cấp database credential của owner khác. Web tiếp tục đặt vé qua các API nghiệp vụ sau khi người dùng mở link chọn ghế; LLM không gọi thao tác giữ ghế/thanh toán. Compose mặc định chạy Neo4j và worker phân tích cảm xúc với hai mô hình thử nghiệm LR và ViSoBERT. Cả hai giữ trạng thái `production_promoted=false`.

Trong `ai-service/llm.py`, mỗi tiến trình có tối đa 16 lượt gọi LLM đồng thời. Lượt chờ slot có giới hạn 1,5 giây và nằm trong thời gian còn lại của yêu cầu. Image mặc định chạy một worker `uvicorn`. Tăng số worker sẽ nhân giới hạn tương ứng.

Compose mặc định đặt `AI_LLM_PROVIDER=openai` (cần `AI_OPENAI_API_KEY`; đặt `disabled` nếu chạy chế độ trích nguồn không gọi LLM). Khi bật `openai`, AI Service gửi tin nhắn, ngữ cảnh hội thoại và đoạn bằng chứng qua HTTPS đến endpoint cấu hình bằng `AI_LLM_BASE_URL`, mặc định là `https://api.openai.com/v1`. Request đặt `store=False` và dữ liệu vẫn chịu chính sách của bên vận hành endpoint.

## Huấn luyện và suy luận cảm xúc

```mermaid
flowchart TD
  Raw[Nguồn thật và manifest quyền dùng] --> Review[Kiểm tra nhãn và provenance]
  Review --> Group[Gom nhóm và họ gần trùng]
  Group --> Split[Train validation và test được khóa]
  Split --> EDA[Phân bố lớp độ dài và nhận xét]
  Split --> Normalize[Chuẩn hóa NFC và khoảng trắng]
  Normalize --> Segment[VnCoreNLP nếu dùng PhoBERT]
  Segment --> Tokenizer[Tokenizer checkpoint đã pin]
  Tokenizer --> Encoder[Encoder theo config của model]
  Encoder --> Head[Classification head ba lớp]
  Head --> Loss[Cross entropy và AdamW]
  Loss --> Validation[Chọn checkpoint bằng Macro F1 validation]
  Validation --> Save[Weights tokenizer metadata và lịch sử]
  Save --> Final[Final test sau khi đóng lựa chọn]
```

Sơ đồ áp dụng cho nhánh transformer; model không cần tách từ đi từ chuẩn hóa thẳng tới tokenizer. Số encoder layer và số tham số lấy từ từng config/model, không suy từ tên. BERT/RoBERTa/DeBERTa có các khác biệt nội bộ; `AutoModelForSequenceClassification` chọn implementation tương ứng và lưu `model_config.json`. Không biểu diễn tất cả như CNN/RNN hoặc nhận đã đề xuất kiến trúc mới.

TF IDF LR là nhánh bổ sung: chuẩn hóa → char n gram 2–5 → TF IDF → Logistic Regression cân bằng lớp → chọn C trên validation. Đây không phải mạng nhiều layer, không có learning rate/epoch DL. Số tham số LR phụ thuộc vocabulary thực fit và được lưu riêng.

Các seed 17/42/73 dùng cùng fingerprint dữ liệu. Batch hiệu dụng tính cả số thiết bị/tích lũy gradient. Epoch hoàn tất và checkpoint tốt nhất khác nhau: có thể chạy đủ ba epoch nhưng chọn checkpoint ở epoch trước. Không dùng final test để chọn checkpoint/ngưỡng.

Chuỗi suy luận runtime của `review-worker` (`services/review-service/src/review_service/worker.py`) chạy model chính trước; nếu độ tin cậy cao nhất `max(scores) < sentiment_review_threshold` (mặc định `0.65`) và đã cấu hình model fallback, worker mới gọi fallback với `reject_truncation=True` và chỉ thay thế kết quả khi fallback hợp lệ có độ tin cậy cao hơn hẳn model chính (`max(fallback_scores) > max(scores)`). Worker không còn luật heuristic ghi đè nhãn (`decision_source="model"`). Bảng Macro-F1 trong báo cáo pilot đo từng model đơn lẻ, không phải phép đo end-to-end của chuỗi fallback kết hợp.

## RAG kết nối Knowledge Base

```mermaid
flowchart TD
  Sources[Nội bộ web và sách PDF] --> Extract[Trích xuất text theo trang và checksum]
  Extract --> Draft[Draft metadata blocks]
  Draft --> Approve[Người phụ trách duyệt phiên bản]
  Approve --> Store[("ai_documents, ai_chunks và ai_chunk_embeddings (pgvector)")]
  Approve --> E5Idx["ai-embedding (E5 384d)"]
  E5Idx --> Store
  Query[Câu hỏi người dùng] --> Scope[Phân scope policy hoặc film education]
  Scope --> Filter[Lọc approved và effective_at]
  Store --> Filter
  Filter --> Retrieve["Hybrid mặc định: BM25 + pgvector HNSW RRF + Neo4j"]
  Retrieve --> Context[Top k ID và nguyên văn chunk]
  Context --> Generate[Responses API trả JSON GroundedAnswer]
  Generate --> Validate[Kiểm schema và citation ID]
  Validate --> Answer[Câu trả lời với nguồn và trang]
```

Kho bền vững là document/chunk trong database của AI (PostgreSQL 15 + pgvector, image `pgvector/pgvector:0.8.0-pg15`). Chunking là 1.200 ký tự, không overlap. Mỗi chunk đã duyệt có một vector E5 (`intfloat/multilingual-e5-small`, 384 chiều) trong bảng `ai_chunk_embeddings` (migration `ai_004`), kèm `model_version` và chỉ mục HNSW cosine. Service `ai-embedding` (`services/ai-service/Dockerfile.embedding`) chạy E5 trên CPU; vector được ghi khi tạo, duyệt hoặc công bố tài liệu, và job `ai-vector-index` bổ sung vector còn thiếu mỗi lần khởi động stack. Cấu hình mặc định là `hybrid`: BM25 và top-50 láng giềng gần nhất từ pgvector được gộp bằng RRF hằng số 60, rồi gộp tiếp với nhánh Neo4j. Khi service embedding lỗi, lượt chat lùi về BM25 và trả `retrieval_fallback`. LLM (`AI_LLM_PROVIDER=openai`) bật mặc định và cần `AI_OPENAI_API_KEY`; đặt `disabled` để chỉ trả đoạn nguồn nguyên văn.

Volume `aidata` tạo bởi `postgres:15-alpine` (musl) dùng được với image pgvector (glibc) vì cùng PostgreSQL 15, nhưng thứ tự collation khác nhau. Sau lần đổi image đầu tiên, chạy `docker compose --env-file .env.microservices exec ai-db reindexdb -U ai_owner -d cinema_ai` trước khi mở ghi.

Policy dùng đoạn nguồn đã duyệt; sinh câu trả lời với citation cho tri thức điện ảnh là nhánh riêng. Giá/ghế/suất chỉ lấy từ owner API vì là dữ liệu thay đổi. Nhập draft không tự duyệt. Trong các CLI pilot, nguồn chỉ được bật tạm trong SQLite RAM; trạng thái file gốc và DB ứng dụng không bị đổi.

Điểm retrieval không tự chứng minh nguồn đủ trả lời. Pilot có câu không có chính sách nhưng vẫn nhận đoạn gần chủ đề. Chất lượng nội dung/citation cần người chấm và gold độc lập; không dùng citation ID hợp lệ làm thay groundedness.

## Đối chiếu thiết kế và code

| Thành phần thiết kế | Code | Bằng chứng |
| --- | --- | --- |
| Planner và giới hạn hành động | `ai_service/llm.py`, `chat.py`, `recommendations.py` | Tests AI và live UI đã ghi ở trạng thái triển khai |
| Chuẩn bị dữ liệu, nhóm, admission | `pipelines/ml/data.py`, `dataset_audit.py` | Source manifest, data card, audit, distribution |
| Train theo config và chọn validation | `train_sentiment.py`, `benchmark.py` | TrainingArguments, model config, lịch sử/checkpoint, validation |
| Bảng ngang và tính tham số | `export_evidence.py` | Model table CSV/Markdown, research evidence, trang ngang Word |
| Ingest và chunk/page provenance | `scripts/ai/prepare_knowledge.py`, `ai_service/rag.py` | KB inventory, chunks JSONL, sample page |
| Truy xuất và sinh có citation | `rag.py`, `llm.py`, `scripts/ai/smoke_rag_answer.py` | Query/top k/context/request/response trong RAG IN OUT |
| Quyết định nhãn có người và audit | `review_service/service.py`, `router/api.py`, `worker.py` | Regression CAS/idempotency, migration owner và moderation UI |

Code path `ai_service/*` và `review_service/*` lần lượt thuộc `services/ai-service/src/` và `services/review-service/src/`. Huấn luyện/evaluate không nằm trong request hay image API. Lệnh cài đặt, cấu hình private, migrations owner và kiểm thử xem runbook; không đưa credential vào báo cáo.
