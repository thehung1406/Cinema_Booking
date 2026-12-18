# Ôn tập Chương 4: Cơ sở tri thức và trợ lý AI sử dụng RAG

> Đối chiếu: `docs/Cinema Booking.docx` (16/12/2026) ↔ mã `services/ai-service/src/ai_service/` (commit `ba5a8a4`). Người phụ trách chính: **Phạm Thế Hùng**. Vũ cần nói được Mục 1, 2, 5, 7 ở mức tổng quan.
> Bằng chứng đo: `docs/reports/AI_RAG_BGE_M3_2026-12-16.md`, `docs/reports/evidence/2026-12-16-*`.

---

## 1. Kiến trúc và ranh giới dữ liệu (Mục 4.1, Hình 4.1)

Trợ lý phục vụ hai nhóm câu hỏi:
1. **Tri thức tĩnh** (cách đặt vé, chính sách, kiến thức điện ảnh) → **RAG** trên tài liệu đã duyệt.
2. **Dữ liệu động** (phim đang chiếu, suất, giá, ghế trống, gợi ý) → **gọi công cụ** tới API đọc nội bộ của Catalog, Cinema, Booking, Review.

**Ba nguyên tắc (`B622`–`B624`):**
| Nguyên tắc | Nội dung | Vì sao |
|---|---|---|
| Cô lập lưu trữ | AI chỉ có `ai_db` + `ai-redis`, không đọc CSDL của dịch vụ khác | Đúng database-per-service; AI không vượt quyền |
| Tách tĩnh và động | Ghế, giá, lịch chiếu **không** được lập chỉ mục vào kho tri thức mà tra trực tiếp | Dữ liệu đổi từng giây; chỉ mục sẽ cũ ngay |
| Giới hạn hành động của LLM | LLM chỉ đọc và tư vấn; **không** có công cụ ghi | Thao tác liên quan đến tiền và ghế phải do người dùng tự xác nhận |

**Dữ liệu gửi sang OpenAI (`B625`):** câu hỏi, ngữ cảnh rút gọn, kết quả API đọc hoặc đoạn trích tài liệu; tối đa 6 tin nhắn gần nhất, mỗi tin ≤ 400 ký tự, đã bỏ các lượt tra cứu đơn cá nhân. **Không** gửi mật khẩu, JWT, khóa, thông tin thẻ. **Chưa** tự ẩn số điện thoại hay email người dùng gõ vào.

**Chịu lỗi:** tối đa 16 lượt gọi OpenAI đồng thời mỗi worker, chờ hàng đợi 1,5 giây, mỗi lượt timeout 8 giây; OpenAI lỗi thì trả 503 và hướng dẫn khách đặt vé trực tiếp. Giới hạn chat: 10 yêu cầu/phút (`ai-redis`).

---

## 2. Xây dựng cơ sở tri thức (Mục 4.2)

### 2.1. Nguồn tài liệu (Bảng 4.1)
| `source_id` | Phạm vi | Ngôn ngữ | Giấy phép |
|---|---|---|---|
| `cinema-booking-guide` | policy | Việt | Tài liệu nội bộ |
| `wikibooks-cinematography-summary` | film_education | Việt (lược dịch) | CC BY-SA 4.0 |
| `open-suny-film-construction` | film_education | **Anh**, PDF 94 trang | CC BY-NC-SA 4.0 (phi thương mại) |

**Câu hỏi giấy phép có thể gặp:** CC BY-NC-SA nghĩa là phải ghi công tác giả (BY), không dùng thương mại (NC), và chia sẻ lại cùng giấy phép (SA). Đồ án là sản phẩm nghiên cứu, không thương mại.

### 2.2. Vòng đời tài liệu
Trích xuất (giữ số trang PDF + SHA-256 của tệp gốc) → bản nháp (`scope`, `effective_at`) → **quản trị viên phê duyệt** (`approved = true`) → phân đoạn → lưu `ai_documents`, `ai_chunks` → nhúng vector vào `ai_chunk_embeddings`.

Pipeline 5 chặng: `fetch_knowledge_sources.py` / `restore_knowledge.py` (tải và kiểm SHA-256) → `prepare_knowledge.py` (trích theo trang) → `rag.upsert_document` (phân đoạn) + `vector_index.py` / job `ai-vector-index` (nhúng) → `build_knowledge_graph.py` (nạp Neo4j) → màn hình quản trị + `knowledge_versions.py` (công bố, khôi phục).

**Vì sao phải duyệt:** chỉ tài liệu có người chịu trách nhiệm mới được vào ngữ cảnh trả lời. Tài liệu sai thì câu trả lời có nguồn vẫn sai.

### 2.3. Phân đoạn (chunking) (Mục 4.2.2)
- **Tối đa 1.200 ký tự, không chồng lấn**, lưu kèm số trang và vị trí ký tự đầu–cuối (provenance).
- **Lý thuyết:** đoạn quá dài thì nhiễu và tốn token; đoạn quá ngắn thì mất ngữ cảnh. *Chồng lấn (overlap)* giúp câu nằm ở ranh giới không bị cắt đôi; nhóm không dùng chồng lấn mà xử lý câu bị cắt ở `support_spans` (bỏ câu đầu bị cắt dở).
- Tham số 1.200 và k = 3 chưa có thực nghiệm chọn được trình bày trong quyển.

### 2.4. Hai cột vector: không phải "embedding hai lần"
| | `ai_chunks.embedding` | `ai_chunk_embeddings.embedding` |
|---|---|---|
| Là gì | **Feature hashing**: băm SHA-256 từng từ vào 256 ô, đếm, chuẩn hóa L2 (`rag.py:40-45`) | **Embedding ngữ nghĩa** BAAI/bge-m3, 1024 chiều |
| Sinh bởi | Python, ngay lúc phân đoạn, không cần mô hình | Container `ai-embedding` (job `ai-vector-index` nhúng bù khi khởi động) |
| Hiểu nghĩa? | Không ("lia máy" khác hoàn toàn "pan") | Có, kể cả Việt ↔ Anh |
| Dùng ở | Chỉ chiến lược `lexical` (mặc định khi chạy AI Service một mình, ví dụ khi test) | `dense`, `hybrid`, `rerank`; chỉ mục **HNSW cosine** |

Ở cấu hình mặc định `hybrid`, vector 256 chiều **không tham gia tính điểm**. Khi `ai-embedding` lỗi, hệ thống lùi về **BM25**, không lùi về `lexical`.

---

## 3. Truy xuất (Mục 4.3.1, công thức 4.1–4.3, Bảng 4.4)

### 3.1. Tiền xử lý
`folded()`: tách dấu Unicode (NFD), đ → d, bỏ dấu, bỏ 18 từ dừng (tôi, bạn, là, và…). `tokens()` giữ 10 cụm từ ghép của miền rạp phim (`dat_ve`, `giu_ghe`, `gia_ve`, `suat_chieu`…). Chỉ xét các đoạn thuộc tài liệu có `approved = true` và `effective_at <= now()`.

### 3.2. BM25, phải viết lại và giải thích được
```
Score(q,d) = Σ_t IDF(t) · f(t,d)·(k₁+1) / ( f(t,d) + k₁·(1 − b + b·|d|/avgdl) )
IDF(t)     = ln( 1 + (N − n(t) + 0,5) / (n(t) + 0,5) )
k₁ = 1,5 ;  b = 0,75
```
- **f(t,d):** số lần từ t xuất hiện trong đoạn d. **k₁** làm điểm **bão hòa**: từ lặp 10 lần không được gấp 10 lần điểm.
- **b:** mức chuẩn hóa theo độ dài; đoạn dài hơn trung bình bị trừ điểm (b = 0: không chuẩn hóa; b = 1: chuẩn hóa hoàn toàn).
- **IDF:** từ hiếm có trọng số cao. Cộng 1 bên trong `ln` để IDF không âm.
- So với TF-IDF: BM25 có bão hòa tần suất và chuẩn hóa độ dài.

### 3.3. Dense, HNSW, RRF
- **Dense:** câu hỏi → `/embed` (bge-m3) → véc-tơ → tìm top-50 đoạn gần nhất bằng toán tử cosine `<=>` của pgvector.
- **Cosine similarity** = (a·b)/(|a||b|), đo góc giữa hai véc-tơ, không phụ thuộc độ dài.
- **HNSW (Hierarchical Navigable Small World):** chỉ mục đồ thị nhiều tầng; tầng trên thưa (bước nhảy xa), tầng dưới dày (tìm chính xác). Tìm láng giềng **gần đúng (ANN)** nhanh, đổi lại có thể bỏ sót một ít so với quét toàn bộ. `iterative_scan` cho phép quét thêm khi kết quả sau lọc bị thiếu.
- **RRF (Reciprocal Rank Fusion) [15]:**
  ```
  Score_RRF(d) = 1/(60 + rank_BM25(d)) + 1/(60 + rank_Dense(d))
  ```
  Gộp theo **thứ hạng**, không theo điểm, nên không cần đưa điểm BM25 (không có trần) và cosine (từ −1 đến 1) về cùng thang. Hằng số 60 làm mượt, để hạng 1 không áp đảo.

### 3.4. Năm chiến lược (Bảng 4.4)
| Chiến lược | Cách chấm | Cần gì | Vai trò |
|---|---|---|---|
| `lexical` | Tích vô hướng vector băm ≥ 0,15, trùng ≥ min(2,\|q\|) từ | Chỉ PostgreSQL | Mặc định khi chạy riêng lẻ, không GPU |
| `bm25` | Công thức 4.1–4.2 | Chỉ PostgreSQL | **Dự phòng tự động** khi embedding lỗi |
| `dense` | bge-m3 + HNSW top-50 | pgvector + ai-embedding | Thử nghiệm qua `/admin/knowledge/search` |
| **`hybrid`** | **RRF(BM25, dense)** | pgvector + ai-embedding + backfill | **Mặc định trong `compose.yml`**, kèm Neo4j |
| `rerank` | RRF lấy top-20 → cross-encoder chấm lại | + dịch vụ reranker | Tăng độ chính xác nhóm đầu |

**Bi-encoder khác cross-encoder:** bi-encoder (bge-m3) mã hóa câu hỏi và đoạn **riêng rẽ**, nên tính trước được và tìm nhanh. Cross-encoder đưa **cả cặp** câu hỏi + đoạn vào mô hình, chính xác hơn nhưng chậm, nên chỉ dùng để chấm lại vài chục ứng viên.

**Hạ cấp an toàn:** `ai-embedding` lỗi → BM25 (ghi `retrieval_fallback`); Neo4j lỗi → chỉ dùng nhánh văn bản.

---

## 4. Đồ thị tri thức Neo4j (Mục 4.2.2, 4.3.1, Bảng 4.2, Hình 4.2)

### 4.1. Lược đồ: 7 nút, 7 quan hệ (`cypher/import.cypher`)
```
KnowledgeRelease ─INCLUDES─────> Claim ─ABOUT──────> Concept <─NAMES─ Alias
       │                           │                                   ^
       └─INCLUDES_ALIAS────────────┼───────────────────────────────────┘
                                   └─SUPPORTED_BY─> Chunk <─HAS_CHUNK─ SourceVersion <─HAS_VERSION─ Source
```
- **Concept:** khái niệm (ví dụ *camera movement*). **Alias:** các tên gọi Việt/Anh đã bỏ dấu ("chuyen dong may quay", "camera movement").
- **Claim:** một phát biểu, có `scope`, `predicate`, `qualifier`, `value`, `status` (đã duyệt hay chờ duyệt).
- **Chunk:** trang PDF hoặc khối văn bản làm bằng chứng. **SourceVersion:** phiên bản + SHA-256.
- **KnowledgeRelease:** bản phát hành **bất biến** (`release_id`), nên có thể công bố bản mới hoặc khôi phục bản cũ mà không làm gián đoạn bản đang phục vụ.

### 4.2. Truy vấn (`retrieve.cypher`), đọc hiểu được
1. Tìm Alias thuộc bản phát hành đang dùng mà **xuất hiện trong câu hỏi**, rồi đi tới Concept.
2. Lấy các Claim về Concept đó, đúng `scope`.
3. Đi tới Chunk → SourceVersion → Source; **chỉ giữ** nguồn nằm trong `eligible_sources` (danh sách `release_id`, `source_id`, `version`, `checksum` đọc từ PostgreSQL).
4. Chạy ở chế độ chỉ đọc, timeout 3 giây.

**Khớp gần:** không có alias khớp chính xác thì nạp tối đa 500 alias, dùng cửa sổ trượt + `SequenceMatcher` ≥ 0,90, chỉ xét alias dài ≥ 8 ký tự, giữ các ứng viên cách ứng viên tốt nhất < 0,04.

**Xác minh hai chiều:** mọi Claim lấy từ Neo4j phải khớp với một đoạn còn hiệu lực trong PostgreSQL. **Đồ thị không bao giờ vượt quyền phê duyệt của CSDL chính.**

### 4.3. Chặn khẳng định (`BLOCKED_GRAPH_STATES`)
- **conflict:** hai Claim trái giá trị trong cùng điều kiện → từ chối khẳng định.
- **ambiguous:** một thuật ngữ trỏ tới nhiều Concept → hỏi lại.
- **uncertain:** chỉ có bằng chứng đang chờ duyệt → từ chối khẳng định.
- **unavailable:** Neo4j lỗi → tiếp tục bằng nhánh văn bản.

### 4.4. `FILM_TERMS`
15 cặp thuật ngữ Việt → Anh ("lia máy" → pan, "góc máy" → camera angle, "cỡ cảnh" → shot…). Chỉ được thêm vào truy vấn để **tăng độ phủ khi xếp hạng**, không làm thay đổi câu hỏi gửi sang bộ kiểm chứng.

### 4.5. Bằng chứng
- Bảng 4.2 (13/11/2026): 5/5 phát biểu khớp vị trí; truy vấn song ngữ lấy được cả đoạn Wikibooks lẫn trang PDF 63; công bố, khôi phục, thu hồi đúng; ca mâu thuẫn và ca chờ duyệt bị chặn (ca mô phỏng).
- **Bảng 4.10:** trên 24 câu pilot, Neo4j trả `no_match` ở 24/24 câu (đồ thị chỉ có 5 phát biểu trên 3 khái niệm), kết quả **giống hệt** khi không có Neo4j, chỉ chậm thêm (268,2 → 301,2 ms).

---

## 5. Kiểm soát căn cứ, 4 lớp (Mục 4.3.1, Hình 4.3, Đoạn mã 5.4)

| Lớp | Hàm | Làm gì |
|---|---|---|
| 1 | `explicit_questions()` | Tách câu hỏi kép (hai dấu "?", hoặc "và/and" có từ hỏi ở cả hai vế) → kiểm chứng riêng từng vế |
| 2 | `covers_specifics()` (trước khi gọi LLM) | Mọi con số trong câu hỏi phải có trong đoạn nguồn; câu hỏi cần thông số (%, ngày, phút, số vé, kg, độ/giây, tối đa, ISO, hotline…) thì đoạn phải có cả số lẫn đơn vị. Không đoạn nào đạt → `no_evidence`, **không gọi OpenAI** |
| 3 | `support_spans()` + JSON Schema `GroundedAnswer` | Tách đoạn thành các câu có mã; danh sách mã hợp lệ thành **enum** của `source_id` → LLM **chỉ có thể** chọn mã có thật. `decision` ∈ {answer, insufficient, clarify}; tối đa 2 câu |
| 4 | `grounded_reply()` hậu kiểm | Từ chối nếu mã sai, câu nguồn không qua lớp 2, câu trả lời lặp lại câu hỏi (`echoes_question`), hoặc có **con số mới** không có trong nguồn. Scope `policy` → trích **nguyên văn** (`extractive = True`) |

**Lý thuyết:**
- **Structured output** nghĩa là ép LLM trả về JSON đúng lược đồ, nhờ đó mã nguồn kiểm tra được.
- **Grounding** là bảo đảm mỗi khẳng định có căn cứ trong nguồn.
- Đánh đổi: chặt quá thì từ chối cả câu lẽ ra trả lời được (F03, F05).

**Ba trạng thái đầu ra:** trả lời có trích dẫn (nguồn + trang) · báo thiếu căn cứ · hỏi lại. ⚠️ Nhánh hỏi lại **chưa xuất hiện** trong lượt đo (`B704`), trong khi `B653` lại viết "đã kiểm chứng".

---

## 6. Vòng lặp Function Calling có giới hạn: `tool_agent` (Mục 4.3.2)

### 6.1. Khi nào chạy
Chỉ với **8 ý định công khai**: `get_showing_films`, `get_upcoming_films`, `search_films`, `get_showtimes`, `get_ticket_prices`, `get_seat_availability`, `get_positive_films`, `recommend`. Các nhánh `knowledge` (RAG), `get_my_booking` (đơn cá nhân) và `out_of_scope` **không** đi vào vòng lặp.

### 6.2. Chu trình (Hình 4.4)
Nạp `<context>` (các mã định danh đã xác thực + tối đa 10 suất từ lượt trước) + tối đa 6 tin nhắn gần nhất + câu hỏi → `llm.tool_loop_step()` (Responses API) → mô hình trả về câu trả lời hoặc yêu cầu gọi công cụ → kiểm tra → chạy → đưa kết quả vào `function_call_output` → lặp lại.

### 6.3. 9 công cụ chỉ đọc (Bảng 4.5)
`resolve_entities` (tên → `film_id`, `theater_id`) · `get_showing_films` · `get_upcoming_films` · `search_films` · `get_showtimes` (ghi nhận `showtime_id` hợp lệ) · `get_seat_availability` · `get_ticket_prices` · `get_positive_films` (Wilson) · `recommend_showtimes` (`party_size` 1–20, ngân sách; `budget_scope = unknown` thì hỏi lại).

### 6.4. Ba lớp kiểm tra trước khi chạy công cụ
1. Tên công cụ phải nằm trong `TOOL_SPECS`.
2. Đối số qua Pydantic `_StrictArgs`, `extra="forbid"` (thừa trường hoặc sai kiểu thì từ chối).
3. `showtime_id` phải nằm trong `allowed_showtime_ids`, tức đã xuất hiện trong ngữ cảnh hoặc vừa được `get_showtimes` / `recommend_showtimes` trả về. **Chống mô hình bịa mã suất.** (Các bản sửa ngày 16–17/12 áp dụng tương tự cho `film_id`, `theater_id`.)

Gọi API đọc: kèm `X-Service-Key`, timeout 5 giây, thử lại tối đa 2 lần (0,15 s, 0,35 s) **chỉ** với lỗi mạng hoặc 5xx; lỗi 4xx thì không thử lại (lỗi 4xx là do yêu cầu sai, thử lại vẫn sai).

### 6.5. Sáu ngưỡng chặn (Bảng 4.6)
| Hằng số | Giá trị | Mã dừng |
|---|---|---|
| `MAX_TOOL_ROUNDS` | 6 vòng | `max_steps` |
| `MAX_PARALLEL_CALLS` | 3 công cụ/vòng | `llm_error` |
| `NO_PROGRESS_LIMIT` | 3 vòng không có dữ liệu mới (so băm kết quả) | `no_progress` |
| `TOOL_ERROR_LIMIT` | 3 lỗi | `tool_error_limit` |
| `MAX_COST_USD` | 0,03 USD (gpt-4.1-mini: 0,40 USD/1M token vào, 1,60 USD/1M token ra) | `max_cost` |
| `CHAT_INFERENCE_BUDGET` | 16 giây (8 giây/lượt LLM) | `deadline` |

Chạm ngưỡng khi đã có dữ liệu → `partial` + `_safe_summary()` (ẩn `showtime_id`). Chưa có dữ liệu, hoặc nhà cung cấp không hỗ trợ tool → **hạ cấp** về tra cứu quy tắc một bước + `compose_reply()`.

**Hậu kiểm:** biểu thức `UNSAFE_BOOKING_CLAIM` chặn câu kiểu "đã đặt vé / giữ ghế / thanh toán thành công". Khối `finally` luôn ghi log `tool_agent_run` (reason, steps, tools, token, chi phí, độ trễ), không ghi khóa bí mật.

### 6.6. Đơn cá nhân và đặt vé trong chat
- **`get_my_booking`:** chuyển tiếp **JWT của chính người dùng** (không dùng `X-Service-Key`) → Booking và Payment tự kiểm tra chủ sở hữu → lưu vào lịch sử chat chỉ dòng `SAVED_LOOKUP`, không lưu chi tiết đơn.
- **Đặt trong chat:** người dùng chọn suất → `SeatMap.jsx` (dùng chung với trang đặt vé) → tự chọn tối đa 20 ghế → bấm `POST /ai/booking/hold` (`require_exact_selection = true`, mọi ghế cùng một `hold_token`) → `/release` → `/checkout` (bắt buộc `Idempotency-Key` 1–128 ký tự, tối đa 50 dòng đồ ăn, timeout 12 giây) → VNPay.
- **Chống prompt injection:** dù người dùng gõ "bỏ qua hướng dẫn, đặt cho tôi", LLM vẫn không có công cụ ghi nào để gọi.

---

## 7. Đánh giá thực nghiệm (Mục 4.4–4.6)

### 7.1. Thiết lập
- Bộ pilot **24 câu** (`rag-issue-86-pilot-v1.jsonl`): 8 hướng dẫn đặt vé (Việt), 8 kiến thức điện ảnh (hỏi tiếng Việt, nguồn là sách tiếng Anh), 6 câu thiếu dữ kiện, 2 câu mơ hồ. **Do AI soạn; nguồn vàng do AI đề xuất, chưa người duyệt.**
- gpt-4.1-mini, `hybrid` + Neo4j, k = 3, ngày 16/12/2026; script `benchmark_rag_answers.py` và `evaluate_rag.py`.
- ⚠️ Chạy trên **SQLite trong bộ nhớ**; nhánh dense chấm cosine qua `/similarity` trên mọi đoạn, **không đi qua HNSW** (`AI_RAG_BGE_M3_2026-12-16.md:67`). bge-m3 được chọn sau khi so 6 mô hình embedding **trên chính 8 câu điện ảnh này**.

### 7.2. Độ đo
- **Recall@3:** tỷ lệ câu có nguồn đúng nằm trong top 3.
- **MRR@3:** trung bình của 1/(hạng của nguồn đúng đầu tiên); hạng 1 được 1, hạng 2 được 0,5, hạng 3 được 0,33.
- **nDCG@3:** có tính vị trí, giảm theo log(hạng + 1), chuẩn hóa theo thứ tự lý tưởng.
- **Độ trễ trung vị / p95:** p95 nghĩa là 95% yêu cầu nhanh hơn giá trị này. Dùng trung vị vì không bị vài giá trị cực lớn kéo lệch.

### 7.3. Kết quả (Bảng 4.7, 4.8, 4.10)
| Chỉ số | Giá trị |
|---|---|
| Hoàn tất / lỗi | 24/24, 0 lỗi |
| Trung vị / p95 độ trễ toàn luồng | 1.756,36 ms / 3.473,88 ms (riêng truy xuất: 285,44 ms) |
| Recall@3 (16 câu có đáp án) | **0,8125**; MRR@3 0,7708; nDCG@3 0,7813 |
| Hướng dẫn đặt vé | Recall 1,0000; trả lời có dẫn chứng **8/8** |
| Kiến thức điện ảnh | Recall **0,6250** (5/8), MRR 0,5417; trả lời **3/8** |
| Thiếu dữ kiện | **6/6** báo thiếu căn cứ |
| Mơ hồ | 1 bị từ chối, 1 được trả lời (I86-B12), **0 hỏi lại** |
| Tổng | dẫn chứng hợp lệ 11/16; từ chối 7/8 |

**Phân tích:**
- Trượt truy xuất ở F02, F06, F08 (BM25 không khớp được từ Việt với văn bản Anh; RRF kéo nguồn đúng ra khỏi top 3, vì dense riêng đạt 6/8 nhưng hybrid chỉ 5/8).
- F03 (quy tắc 180 độ), F05 (ánh sáng noir): đã có nguồn đúng nhưng LLM chọn `insufficient`. Đây là cái giá của kiểm soát chặt.
- Kết luận chương: kiểm soát căn cứ hạn chế được câu trả lời thiếu dẫn chứng; độ phủ xuyên ngôn ngữ phụ thuộc vào tầng truy xuất.

### 7.4. Ba giới hạn (Mục 4.5)
1. Bộ câu do AI soạn, nạp vào SQLite.
2. Chưa có người chấm độ đúng ngữ nghĩa và độ đầy đủ. Chỉ số hiện tại là **kỹ thuật**.
3. Nhánh tra cứu API chưa có đánh giá định lượng; kết quả UC15 ở Phụ lục B thuộc `react_lookup` cũ, không phải `tool_agent`.

---

## 8. Câu hỏi tự kiểm tra

1. Vì sao không đưa lịch chiếu và ghế trống vào kho RAG?
2. Viết công thức BM25 và giải thích k₁, b, IDF.
3. RRF gộp điểm hay gộp hạng? Vì sao?
4. HNSW là gì? Vì sao gọi là "gần đúng"?
5. Vector 256 chiều và vector 1024 chiều khác nhau thế nào? Vì sao vẫn giữ cả hai?
6. Neo4j làm được gì mà vector không làm được? Vì sao Bảng 4.10 không thấy tác dụng?
7. Kể 4 lớp kiểm soát căn cứ. Lớp nào chặn được mà không cần gọi OpenAI?
8. Enum `source_id` trong JSON Schema có tác dụng gì?
9. Kể 9 công cụ và 6 ngưỡng chặn. `allowed_showtime_ids` chống được gì?
10. Vì sao LLM không được giữ ghế? Luồng "Đặt trong chat" đi qua những endpoint nào?
11. Recall@3 khác MRR@3 thế nào? Vì sao nhóm điện ảnh chỉ 5/8?
12. Lượt đo có đi qua HNSW không? bge-m3 được chọn ra sao? (nói thật)

→ Câu hỏi phản biện liên quan: `docs/phan-bien-2026-12-20.md`, mục G.
