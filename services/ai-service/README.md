# AI Service

Cập nhật 12/11/2026. Owner của chatbot, lịch sử hội thoại, Knowledge Base và RAG; có PostgreSQL, Redis, Alembic và image riêng. Compose mặc định chờ Neo4j sẵn sàng trước khi chạy AI Service. User ID là tham chiếu ngoài miền. AI không nhận credential database của owner khác, JWT signing key, SMTP hay payment secret.

## Kiến trúc hiện tại

- Xác thực và quyền hiện hành qua private Identity API. Đọc phim, rạp, suất, giá, ghế và thống kê cảm xúc qua typed HTTP APIs của các owner.
- Planner gọi Responses API để nhận dữ liệu theo schema. AI Service kiểm tra công cụ và tham số, rồi giải tên thành ID qua owner API. Model không tự chọn URL, SQL hoặc thực hiện thao tác ghi.
- Chat đưa thẻ suất và link tới màn hình chọn ghế. Giữ ghế, tạo đơn và thanh toán tiếp tục qua luồng ứng dụng.
- PostgreSQL lưu lịch sử chính; Redis phục vụ rate limit và cache ngữ cảnh có TTL. Cập nhật hội thoại kiểm tra phiên bản và quyền sở hữu.
- KB chỉ truy xuất tài liệu đã duyệt, đúng scope/ngày hiệu lực. Có lexical, BM25, dense, hybrid và tùy chọn reranker. Embedding/reranker chạy riêng, không truy cập DB.
- LLM mặc định tắt. Đặt `AI_LLM_PROVIDER=openai` và cung cấp `AI_OPENAI_API_KEY` trong cấu hình riêng để bật. Model mặc định là `gpt-4.1-mini`, có thể đặt qua `AI_OPENAI_MODEL`.
- Mỗi tiến trình `ai-service` có tối đa 16 lượt gọi LLM đồng thời. Lượt chờ slot có giới hạn 1,5 giây và nằm trong thời gian còn lại của yêu cầu. Dockerfile chạy một worker `uvicorn` theo mặc định.
- Tin nhắn, ngữ cảnh và các đoạn căn cứ hoặc kết quả công cụ được gửi qua HTTPS đến `AI_LLM_BASE_URL`, mặc định là `https://api.openai.com/v1`. AI Service dùng khóa API để xác thực với endpoint và không ghi khóa vào trace. Request đặt `store=False` và dữ liệu vẫn chịu chính sách của bên vận hành endpoint.

## Chạy và quản lý schema

Từ root, xem [vận hành AI](../../docs/runbooks/ai.md). Máy local đã cấu hình dùng:

```powershell
& scripts/ai/start_chat.ps1
```

Khởi tạo mới hoặc chạy toàn bộ stack theo [runtime chung](../../docs/runbooks/final-runtime.md); không chạy lại initializer/transfer trên dữ liệu đã có.

- Gateway: `/api/ai/*`, `/api/admin/documents*`, `/api/admin/knowledge*`.
- Health riêng: `http://127.0.0.1:8082/health/ready`.
- DB: `ai_documents`, `ai_chunks`, `ai_knowledge_revisions`, `ai_conversations`, `ai_messages`; migrations `ai_001 → ai_003`.
- `ai-migrate` quản lý schema owner. Job `ai-backfill` thuộc profile migration, không nằm trong luồng khởi động chatbot.

## KB và kiểm chứng

Chuẩn bị nguồn, PDF/provenance và nhập draft bằng `scripts/ai/prepare_knowledge.py`, `scripts/ai/import_knowledge.py`. CLI nhập qua API cần token có `knowledge.manage`. Quản trị viên có thể soạn và xem bản nháp tại `/admin/documents`, sau đó công bố hoặc khôi phục một phiên bản. Bản đang phục vụ tiếp tục có hiệu lực trong lúc chờ duyệt. Xem [cách chạy Neo4j và demo KB](../../docs/AI_GRAPH_DEMO.md).

DB lưu chunks cùng biểu diễn lexical hash dạng JSON. Dense E5 tính điểm qua tiến trình suy luận riêng; chưa có vector database hay chỉ mục dense được lưu bền vững. Output pilot không thay kết quả đánh giá học thuật.

Lệnh môi trường, kiểm thử Python/UI và RAG: [AI_RUNBOOK.md](../../docs/AI_RUNBOOK.md). Kết quả đã chạy và giới hạn: [AI_IMPLEMENTATION_STATUS.md](../../docs/AI_IMPLEMENTATION_STATUS.md). Hướng dẫn demo qua API thật: [AI_LOCAL_CHAT.md](../../docs/AI_LOCAL_CHAT.md).
