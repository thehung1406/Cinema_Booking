# Ôn tập Chương 1 + 2: Cơ sở lý thuyết và thiết kế kiến trúc microservices

> Đối chiếu: `docs/Cinema Booking.docx` (16/12/2026) ↔ mã nguồn commit `ba5a8a4`. `Bxxx` là số khối trong quyển.
> Cách học: đọc phần **"Hiểu"** trước, sau đó xem **"Trong đồ án"** để nối lý thuyết với hệ thống của mình, cuối cùng tự trả lời **"Tự kiểm tra"** thành lời mà không nhìn tài liệu.

---

## PHẦN I. CHƯƠNG 1: TỔNG QUAN VÀ CƠ SỞ LÝ THUYẾT

### 1.1. Khảo sát hệ thống hiện có (Mục 1.1.1, Bảng 1.1)

**Trong đồ án:** nhóm so sánh với các chuỗi rạp (CGV, Lotte, Galaxy) và các nền tảng trung gian (MoMo) theo 5 tiêu chí: kiến trúc, giữ ghế và chống cấp trùng vé, phân tích cảm xúc, trợ lý AI có nguồn, quản trị và đối soát.

**Cần hiểu đúng:** so sánh dựa trên những gì các hệ thống đó **công bố**. Họ đóng mã nguồn, nên nhóm không so được hiệu năng, chỉ so được mức minh bạch và phạm vi chức năng.

**Tự kiểm tra:** Đề tài khác các hệ thống thương mại ở điểm nào? Vì sao không thể nói "tốt hơn CGV"?

---

### 1.2. Phân tích cảm xúc tiếng Việt (Mục 1.1.2, 1.6.1)

**Hiểu:**
- **Phân tích cảm xúc (sentiment analysis):** nhận đầu vào là văn bản, dự đoán nhãn (tích cực / trung lập / tiêu cực).
- **ABSA (Aspect-Based Sentiment Analysis):** phân tích cảm xúc theo từng khía cạnh (diễn xuất, kịch bản, âm thanh…). Đồ án chỉ dùng khía cạnh tổng quát (GENERAL), tức là cảm xúc chung của cả câu.
- **Mô hình tiền huấn luyện (pre-trained):** mô hình đã học ngôn ngữ trên một kho văn bản rất lớn, sau đó được **tinh chỉnh (fine-tune)** trên dữ liệu có nhãn của bài toán.
  - **PhoBERT:** RoBERTa cho tiếng Việt, cần tách từ trước bằng VnCoreNLP ("học_sinh").
  - **ViSoBERT:** tiền huấn luyện trên văn bản mạng xã hội tiếng Việt (viết tắt, khẩu ngữ).
  - **ViDeBERTa:** kiến trúc DeBERTaV3, tách riêng thông tin *nội dung* và *vị trí* của từ trong cơ chế chú ý.
  - **mBERT, XLM-R:** đa ngôn ngữ (100+ ngôn ngữ), không chuyên tiếng Việt.
- **Lớp trung lập** luôn ít mẫu hơn hai lớp còn lại → dữ liệu mất cân bằng → mô hình dễ bỏ qua lớp này.

**Trong đồ án:** Chương 3 so sánh 5 Transformer với TF-IDF + hồi quy logistic (LR). Chi tiết ở file ôn tập Chương 3.

---

### 1.3. RAG và Đồ thị tri thức (Mục 1.1.3, Bảng 1.2)

**Hiểu: RAG (Retrieval-Augmented Generation)**
- LLM chỉ biết những gì có trong trọng số của nó, không biết tài liệu riêng của rạp và dễ **bịa (hallucination)**.
- RAG gồm hai bước: (1) **truy xuất (retrieve)** các đoạn tài liệu liên quan đến câu hỏi; (2) đưa các đoạn đó vào prompt để LLM **sinh (generate)** câu trả lời dựa trên chúng.
- Hai cách truy xuất:
  - **Từ khóa (sparse), ví dụ BM25:** đếm từ trùng, có trọng số theo độ hiếm của từ. Giỏi với tên riêng, mã số; kém với từ đồng nghĩa và câu hỏi khác ngôn ngữ với tài liệu.
  - **Véc-tơ (dense):** mã hóa câu hỏi và đoạn văn thành véc-tơ, so độ gần (cosine). Hiểu nghĩa, nhưng có thể trả về đoạn "đúng chủ đề" mà không chứa dữ kiện được hỏi.

**Hiểu: Đồ thị tri thức (Knowledge Graph, KG)**
- Mô hình **Property Graph** (Neo4j): **nút** có nhãn, **cạnh** có hướng và có tên quan hệ, cả hai đều mang **thuộc tính**.
- Ví dụ trong đồ án: `Alias("lia máy") -[:NAMES]-> Concept(camera movement) <-[:ABOUT]- Claim -[:SUPPORTED_BY]-> Chunk(trang 63)`.

**Vì sao kết hợp KG + RAG (Bảng 1.2):** RAG thuần gặp 3 hạn chế: (1) đứt ngữ cảnh khi một khái niệm nằm rải ở nhiều tài liệu; (2) lệch từ vựng giữa tiếng Việt và tiếng Anh; (3) không biểu diễn được mâu thuẫn hoặc đa nghĩa. KG bổ sung: ánh xạ thuật ngữ song ngữ, phát hiện mâu thuẫn/đa nghĩa để **chặn khẳng định**, truy vết phiên bản và checksum. RAG vẫn cung cấp nguyên văn đoạn bằng chứng cho LLM.

**Lưu ý khi bảo vệ:** trên bộ 24 câu ở Chương 4, Neo4j không làm thay đổi kết quả (Bảng 4.10). Lý thuyết đúng, nhưng bằng chứng thực nghiệm còn mỏng.

**Tự kiểm tra:** RAG giải quyết vấn đề gì của LLM? Sparse khác dense ở đâu? Ba hạn chế của RAG thuần mà KG bù đắp là gì?

---

### 1.4. Function Calling và ReAct (Mục 1.1.4, Hình 1.1, Bảng 1.3)

**Hiểu:**
- **Dữ liệu tĩnh** (hướng dẫn đặt vé) thì lập chỉ mục cho RAG được. **Dữ liệu động** (số ghế trống thay đổi từng giây) thì phải **tra cứu tại thời điểm hỏi**.
- **Function Calling (Tool Use):** ứng dụng mô tả các hàm bằng **JSON Schema** (tên, tham số, kiểu). Mô hình không tự chạy hàm; nó trả về *yêu cầu gọi hàm* kèm đối số. **Ứng dụng** kiểm tra đối số, chạy hàm, rồi gửi kết quả lại cho mô hình. `parallel_tool_calls` cho phép gọi nhiều hàm trong một lượt. Toolformer [10] cho thấy mô hình có thể học cách chọn công cụ.
- **ReAct [12] = Reasoning + Acting:** lặp các bước **Thought** (suy nghĩ cần gì) → **Action** (gọi công cụ) → **Observation** (nhận kết quả) → … cho đến khi đủ dữ liệu để trả lời. Dùng cho câu hỏi nhiều bước: tên phim → `film_id` → danh sách suất → `showtime_id` → giá và ghế.

**So sánh (Bảng 1.3):**
| | Chain-of-Thought thuần | Function Calling 1 bước | ReAct có giới hạn (đồ án) |
|---|---|---|---|
| Dữ liệu sống | Không | Có, 1 lời gọi | Có, nhiều vòng |
| Câu hỏi nhiều bước | Dễ nhầm | Hạn chế | Tự nối chuỗi, tối đa 3 lời gọi song song mỗi vòng |
| Kiểm soát | Dễ bịa số | Kiểm tham số 1 lần | Chỉ công cụ đọc, Pydantic strict, ràng buộc `showtime_id`, hậu kiểm |
| Chi phí | 1 lượt gọi LLM | 1–2 lượt | Có trần: 6 vòng, 3 lỗi, 3 vòng không có dữ liệu mới, 0,03 USD, 16 giây |

**Vì sao cần giới hạn:** không có giới hạn thì mô hình có thể gọi lặp vô tận, tốn tiền, chậm, hoặc chạy vòng tròn.

**Tự kiểm tra:** Ai thực sự chạy hàm, mô hình hay ứng dụng? Thought/Action/Observation là gì? Kể 6 giới hạn của vòng lặp.

---

### 1.5. Công nghệ frontend (Mục 1.2)

| Công nghệ | Vai trò | Trong đồ án |
|---|---|---|
| **React** (19) | Xây giao diện từ các component tái sử dụng, giao diện thay đổi theo state | Thẻ phim, bộ lọc suất, sơ đồ ghế (`SeatMap.jsx` dùng chung cho trang đặt vé và đặt trong chat), khung chat |
| **React Router** | Định tuyến phía client | Các trang danh sách, chi tiết, chọn ghế, lịch sử, `/admin/*` |
| **Vite** (6) | Dev server nhanh (ES modules, HMR), build tối ưu | `npm run build` |
| **Axios** | Client HTTP, có interceptor | Gắn token, tự làm mới token khi hết hạn |
| **Tailwind CSS** (4) | CSS theo lớp tiện ích | Màu trạng thái ghế: trống, đang giữ, đã bán |

Giao diện **không quyết định** ghế có giữ được hay không: Booking Service kiểm tra lại trạng thái ở phía máy chủ.

---

### 1.6. Công nghệ backend (Mục 1.3)

**FastAPI:** framework Python bất đồng bộ (ASGI), kiểm tra dữ liệu bằng Pydantic, tự sinh tài liệu OpenAPI. Mỗi dịch vụ là một ứng dụng FastAPI.

**Kiến trúc microservices [13]:**
- Mỗi dịch vụ phụ trách **một miền nghiệp vụ** và **sở hữu dữ liệu của mình** (database-per-service).
- Ưu điểm: triển khai và mở rộng độc lập, lỗi được cô lập, ranh giới rõ, mỗi dịch vụ có thể dùng công nghệ riêng.
- Nhược điểm: không có giao dịch ACID xuyên dịch vụ, gọi qua mạng (chậm, có thể lỗi), dữ liệu chỉ nhất quán cuối cùng, vận hành và kiểm thử phức tạp hơn.
- So với **monolith**: monolith đơn giản hơn, giao dịch dễ hơn, phù hợp quy mô nhỏ. Phải tự nói được vì sao nhóm vẫn chọn microservices (để giải và kiểm chứng bài toán nhất quán phân tán; tách AI và mô hình nặng khỏi luồng bán vé).

**SQLModel + Alembic:** SQLModel = SQLAlchemy (ORM) + Pydantic, ánh xạ class Python sang bảng. Alembic quản lý **migration có phiên bản** (ví dụ `booking-service/alembic/versions/013_row_lock_concurrency.py`). Thay đổi schema được viết thành mã, chạy lại được và quay lui được.

**RabbitMQ và AMQP:**
- Broker trung gian: **producer** gửi thông điệp → **exchange** định tuyến → **queue** → **consumer** xử lý.
- Lợi ích: tách rời bên gửi và bên nhận (không phải chờ nhau), chịu được khi một bên tạm chết, có thể thử lại.
- **Virtual host:** không gian tách biệt (user, quyền, queue riêng). Đồ án dùng `/cinema-public` và `/cinema-private`.
- **DLQ (Dead Letter Queue):** nơi chứa thông điệp lỗi quá số lần thử lại, để không chặn hàng đợi chính và để đối soát sau.
- **Publisher confirm:** broker xác nhận đã nhận thông điệp. Relay chỉ đánh dấu "đã gửi" khi nhận được xác nhận.

**Transactional Outbox, Inbox, Saga** (`B369`): xem kỹ ở file Chương 5–6, mục luồng thanh toán. Tóm tắt:
- **Outbox:** ghi sự kiện vào bảng của chính dịch vụ, *trong cùng giao dịch* với dữ liệu, rồi một relay gửi đi. Giải quyết vấn đề "dual write".
- **Inbox:** bên nhận lưu `event_id` đã xử lý để bỏ qua thông điệp lặp.
- **Saga:** chuỗi giao dịch cục bộ nối nhau bằng sự kiện, có bước bù khi thất bại.

---

### 1.7. Cơ sở dữ liệu (Mục 1.4)

**PostgreSQL (1.4.1):**
- **ACID:** Atomicity (tất cả hoặc không gì cả), Consistency (thỏa ràng buộc), Isolation (giao dịch không thấy dữ liệu dở dang của nhau), Durability (đã commit thì không mất).
- **MVCC:** mỗi giao dịch thấy một "ảnh chụp" dữ liệu; người đọc không chặn người ghi. Mức cô lập mặc định là **READ COMMITTED**.
- **Khóa hàng bi quan `SELECT … FOR UPDATE`:** khóa các dòng đã đọc cho tới khi giao dịch kết thúc; giao dịch khác muốn khóa cùng dòng phải chờ.
- **Trong đồ án:** bảng `seat_status` giữ toàn bộ vòng đời ghế (AVAILABLE / HOLD / BOOKED), `hold_token`, `hold_expired_at`, `version`, `UNIQUE(showtime_id, seat_id)`. Thứ tự khóa cố định booking → ghế (theo `seat_id`) → vé. Ràng buộc unique: `uq_pending_user_show_booking`, `uq_booking_user_idempotency`, `uq_payment_pending_checkout`. Claim inbox bằng `INSERT … ON CONFLICT DO NOTHING`.

**Redis (1.4.2):** kho key-value trong RAM, có TTL, rất nhanh nhưng không phải nơi lưu dữ liệu nghiệp vụ bền vững.
- `identity-redis`: giới hạn tần suất đăng nhập và đổi mật khẩu theo IP và tài khoản (chống dò mật khẩu).
- `ai-redis`: **chỉ** đếm số yêu cầu chat (10 yêu cầu/phút, bộ đếm hết hạn sau 60 giây). Nội dung hội thoại lưu ở PostgreSQL `ai_db`.

**Phân định (1.4.3):** dữ liệu cần ACID (tài khoản, phiên, ghế, đơn, thanh toán, vé) nằm ở PostgreSQL; bộ đếm tạm, không cần bền vững nằm ở Redis.

**Tự kiểm tra:** Giải thích bốn chữ ACID. MVCC là gì? Vì sao không giữ ghế trên Redis? Redis trong đồ án làm đúng hai việc gì?

---

### 1.8. Thanh toán và bảo mật (Mục 1.5)

**VNPay:**
- Luồng: Payment tạo URL có chữ ký → người dùng thanh toán trên trang VNPay → VNPay gọi **IPN** đến máy chủ (server-to-server) **và** chuyển trình duyệt về **Return URL**.
- **HMAC-SHA512:** băm có khóa bí mật chung giữa VNPay và merchant; chứng minh tham số không bị sửa và đúng là do VNPay gửi.
- Máy chủ kiểm tra: chữ ký, mã tham chiếu, **số tiền**. IPN là căn cứ cập nhật trạng thái; Return URL chỉ để hiển thị cho người dùng.
- Đồ án đặt `vnp_ExpireDate = min(hạn của đơn, thời điểm tạo + 10 phút)` (`payment-service/.../router/api.py:96`).

**Xác thực và phân quyền:**
- **JWT (RFC 7519):** `header.payload.signature` (base64url). Payload chứa `sub`, `exp`, `sid`… Ai cũng đọc được payload; chữ ký chỉ chống **sửa**, không chống **đọc**.
- **HS256:** ký bằng một khóa bí mật đối xứng. **`kid`:** mã định danh khóa, cho phép xoay khóa.
- **Access token 15 phút, refresh token 7 ngày, xoay vòng** trong cookie **HttpOnly** (JavaScript không đọc được, nên khó bị đánh cắp qua XSS).
- `login_sessions` lưu **SHA-256 của refresh token** và `revoked_at`. Access token mang `sid`, và mỗi lần kiểm tra token hệ thống đều tra phiên, nên thu hồi có hiệu lực ngay (`tokens.py:60-65`). Nếu refresh token cũ bị dùng lại → thu hồi cả phiên.
- **bcrypt:** băm mật khẩu có salt và chậm có chủ đích, chống dò hàng loạt.
- **RBAC:** người dùng → vai trò → quyền (ví dụ `reports.view`). 4 vai trò: ADMIN, MANAGER, STAFF, USER. Ngoài vai trò còn kiểm tra **quyền sở hữu** (khách chỉ xem đơn của mình).
- **CORS:** trình duyệt chặn request khác nguồn nếu máy chủ không cho phép. **`X-Service-Key`:** khóa cho các lời gọi nội bộ giữa dịch vụ.

**Tự kiểm tra:** IPN khác Return URL thế nào? JWT có mã hóa nội dung không? Vì sao refresh token để trong cookie HttpOnly? Đăng xuất thì access token còn dùng được không?

---

### 1.9. AI trong hệ thống (Mục 1.6) và hạ tầng (Mục 1.7)

- Hai loại câu hỏi: "Cách đặt vé?" → **RAG** trên kho tri thức đã duyệt; "Tối nay còn suất nào 2 ghế?" → **API nghiệp vụ** lấy dữ liệu sống.
- Đặt vé trong chat: người dùng tự chọn ghế và tự bấm xác nhận; LLM không có quyền ghi.
- **Docker:** đóng gói ứng dụng cùng thư viện thành *image*; chạy thành *container* cách ly. **Docker Compose:** khai báo nhiều container, mạng nội bộ, volume (dữ liệu tồn tại qua các lần khởi động), healthcheck (dịch vụ sẵn sàng chưa).

---

## PHẦN II. CHƯƠNG 2: PHÂN TÍCH YÊU CẦU VÀ THIẾT KẾ

### 2.1. Mô tả nghiệp vụ (Mục 2.1)

**Quy trình vận hành (`B402`–`B404`):** quản trị viên khai báo phim, rạp, loại phòng, phòng, ghế, giá → tạo suất chiếu → **đồng bộ kho ghế sang Booking** (CLOSED → OPEN) → khách giữ ghế 600 giây → chọn combo → giá được chốt vào đơn → thanh toán VNPay → HOLD → BOOKED, vé được phát hành một lần, gửi email → nhân viên check-in.

**Tác nhân (Mục 2.1.1):**
| Tác nhân | Quyền chính |
|---|---|
| Quản trị viên | Toàn bộ quyền của Nhân viên quản lý + quản lý nhân viên, RBAC, tài liệu chatbot, báo cáo, đối soát |
| Nhân viên quản lý | Phim, rạp, phòng, ghế, lịch chiếu, giá, kiểm duyệt đánh giá |
| Nhân viên bán vé | Tra cứu đơn, check-in vé điện tử, tư vấn (không bán hay in vé tại quầy) |
| Khách hàng | Đặt vé, combo, lịch sử, tài khoản, đánh giá (phải **đã mua vé** phim đó), chatbot |
| Khách vãng lai | Xem phim, suất, đánh giá công khai, đăng ký, đăng nhập |
| *Tổng quát hóa UML* | "Nhân viên" là cha của 3 vai trò nội bộ; "Khách vãng lai" là cha của "Khách hàng" |

**Yêu cầu phi chức năng (Mục 2.1.3):** bảo mật (RBAC, JWT, bcrypt, rate limit), hiệu năng và giới hạn (giữ ghế 600 giây, tối đa 20 ghế; chat 10 yêu cầu/phút; OpenAI 8 giây, 16 lượt đồng thời; báo cáo tối đa 367 ngày), nhất quán (khóa bi quan + unique + Outbox/Inbox).

**Lý thuyết:** yêu cầu **chức năng** = hệ thống *làm gì* (16 UC); yêu cầu **phi chức năng** = hệ thống làm *tốt đến mức nào* (bảo mật, hiệu năng, độ tin cậy, khả năng bảo trì).

---

### 2.2. Use case (Mục 2.2, Bảng 2.1, Hình 2.1–2.4)

**Lý thuyết UML use case:** tác nhân (actor), ca sử dụng (use case), quan hệ:
- **include:** UC A *luôn* gọi UC B (ví dụ đặt vé *include* giữ ghế).
- **extend:** UC B *có thể* mở rộng A khi có điều kiện (ví dụ chọn combo *extend* đặt vé).
- **generalization:** kế thừa giữa các tác nhân hoặc giữa các UC.

**16 UC, chia theo tác nhân:**
- Quản trị và quản lý: UC01 phim · UC02 phòng và ghế · UC03 lịch chiếu và đồng bộ kho ghế · UC04 giá vé · UC05 nhân viên và RBAC (chỉ admin) · UC06 tài liệu chatbot (admin) · UC07 báo cáo và CSV (admin) · UC08 kiểm duyệt đánh giá
- Nhân viên bán vé: UC09 tra cứu đơn và check-in · UC10 tra cứu thông tin để hỗ trợ khách
- Khách: UC11 tra cứu phim/suất/ghế · **UC12 đặt vé** · UC13 tài khoản · UC14 lịch sử và QR · **UC15 trợ lý AI** · **UC16 đánh giá phim**
- Ba UC được phân rã chi tiết: UC12 (Hình 2.2), UC15 (Hình 2.3), UC16 (Hình 2.4).

**Tự kiểm tra:** include khác extend thế nào? Cho ví dụ trong UC12.

---

### 2.3. Biểu đồ lớp thực thể (Mục 2.3.1, Bảng 2.2, Hình 2.5)

**Lý thuyết:**
- **Association:** liên kết thông thường.
- **Aggregation (◇):** quan hệ "có", phần có thể tồn tại độc lập với toàn thể. Ví dụ Theater – CinemaRoom – Seat.
- **Composition (◆):** phần **không tồn tại** nếu không có toàn thể; xóa cha thì xóa con. Ví dụ Booking – Ticket, AIConversation – AIMessage, KnowledgeDocument – KnowledgeChunk.

**29 thực thể theo dịch vụ:**
| Dịch vụ | Thực thể | Số |
|---|---|---|
| Identity | User, Role, Permission, RolePermission | 4 |
| Catalog | Film, Genre, FilmGenre, Format, FilmFormat, FoodItem, ComboItem | 7 |
| Cinema | Theater, RoomType, CinemaRoom, SeatType, Seat, Showtime | 6 |
| Booking | SeatStatus, Booking, Ticket, BookingFoodItem | 4 |
| Payment | Payment | 1 |
| Review | Review, ReviewSentiment | 2 |
| AI | KnowledgeDocument, KnowledgeChunk, AIConversation, AIMessage | 4 |
| Notification | DeliveryJob | 1 |

Ngoài ra có các **bảng hạ tầng** không tính trong 29: `login_sessions`, `sentiment_decisions`, `ai_knowledge_revisions`, `ai_chunk_embeddings`, `delivery_attempts`, `outbox_events`, `inbox_events`.

**Nguyên tắc quan trọng:** giữa các dịch vụ **không có khóa ngoại**, chỉ tham chiếu bằng ID hoặc **snapshot** (bản chụp bất biến, ví dụ giá và tên phim được chụp vào đơn tại thời điểm đặt). Vì sao phải chụp: giá có thể đổi sau đó, nhưng đơn phải giữ đúng giá lúc mua.

**Tổ chức mã trong mỗi dịch vụ (Bảng 2.3):** `router/` (endpoint) → tầng nghiệp vụ (`service.py`, `reservations.py`, `chat.py`…) → `models/` (SQLModel) → tiến trình nền (`worker.py`, `relay.py`).

---

### 2.4. Thiết kế CSDL (Mục 2.3.2, Hình 2.6–2.13, Bảng 2.4–2.6)

**Lý thuyết database-per-service:** mỗi dịch vụ một CSDL; không dịch vụ nào đọc thẳng CSDL của dịch vụ khác; muốn dữ liệu thì gọi API hoặc nghe sự kiện. Đồ án có **8 CSDL**, **20 khóa ngoại** nằm hoàn toàn bên trong từng CSDL.

**Ràng buộc chính (Bảng 2.5):**
- Tiền dùng `NUMERIC(12,2)` (không dùng float vì sai số làm tròn), thời gian có múi giờ.
- Cinema: tên ghế duy nhất trong phòng; chống trùng khung giờ suất chiếu trong cùng phòng.
- Booking: `UNIQUE(showtime_id, seat_id)`; `CHECK` buộc HOLD phải có đủ `hold_by_user_id`, `hold_token`, `hold_expired_at`, `hold_configuration_digest`; trigger giữ `bookings.hold_token` bất biến; `ticket_code` duy nhất.
- Payment: `merchant_ref` duy nhất; `(provider, transaction_ref)` duy nhất; PAID không lùi trạng thái.
- Review: `(user_id, film_id)` duy nhất, tức mỗi người một đánh giá cho mỗi phim.
- AI: `ai_chunk_embeddings.chunk_id` tham chiếu `ai_chunks`, xóa cascade, có chỉ mục HNSW.

**Máy trạng thái (Bảng 2.6), phải vẽ lại được:**
```
seat_status : AVAILABLE ──giữ──> HOLD ──thanh toán hợp lệ──> BOOKED
                  ^                │
                  └──hết hạn/hủy───┘
bookings    : PENDING ──> CONFIRMED | EXPIRED | CANCELLED
payments    : status PENDING ──> PAID | FAILED | CANCELLED   (PAID không lùi)
              fulfillment_outcome  PENDING ──> CONFIRMED | REJECTED
              reconciliation_status OPEN ──> RESOLVED  (khi IPN muộn hoặc bị từ chối)
tickets     : PENDING ──> ISSUED ──> USED | CANCELLED
```

**Luồng cảm xúc (2.3.2.4):** tạo hoặc sửa đánh giá → lưu kèm `content_version` → tạo việc chờ trong `review_sentiments` → worker chạy LR; nếu xác suất lớn nhất < 0,65 thì gọi ViSoBERT, chỉ nhận kết quả khi ViSoBERT tự tin hơn.

**Luồng tri thức (2.3.2.5):** `ai_documents` (phiên bản, `approved`, `effective_at`) → `ai_chunks` → `ai_chunk_embeddings` (bge-m3 1024 chiều, HNSW cosine). Dữ liệu động lấy qua API đọc nội bộ. Câu trả lời phải có citation ID hợp lệ.

---

### 2.5. Biểu đồ tuần tự (Mục 2.3.3, Hình 2.14–2.19)

**Lý thuyết:** biểu đồ tuần tự thể hiện các đối tượng (lifeline) trao đổi thông điệp theo thời gian; có message đồng bộ/bất đồng bộ, khung `alt` (rẽ nhánh), `loop`, `opt`.

**6 luồng chính, phải kể được từng bước:**
1. **Đặt vé GĐ1 (Hình 2.14):** Booking đọc cấu hình từ Cinema → `FOR UPDATE` theo `seat_id` → HOLD 600 giây + `hold_token` → `POST /bookings` kiểm tra user và token → lấy giá từ Cinema và Catalog → đơn PENDING.
2. **Đặt vé GĐ2 (Hình 2.15):** Payment ký URL → IPN (HMAC) → `payments` + Outbox → relay → `PaymentCaptured.v1` → Booking: Inbox → kiểm tra hạn và `hold_token` → BOOKED, CONFIRMED → `PaymentBookingResult.v1` + yêu cầu email.
3. **Báo cáo (Hình 2.16):** Gateway kiểm tra `reports.view` qua Identity → gọi song song hai đợt tới Booking, Cinema, Review, Catalog → JSON hoặc CSV.
4. **Chatbot tra cứu (Hình 2.17):** kiểm tra phiên → rate limit → vòng lặp tool tối đa 6 vòng, 3 lời gọi song song → API đọc của 4 dịch vụ.
5. **Chatbot RAG (Hình 2.18):** truy xuất hybrid (BM25 + pgvector + RRF + Neo4j) trên tài liệu đã duyệt → LLM sinh câu trả lời kèm citation → kiểm tra lại → lưu.
6. **Đánh giá (Hình 2.19):** kiểm tra điều kiện → lưu theo `content_version` → hàng đợi → LR/ViSoBERT → `review_sentiments`.

Cộng thêm 12 biểu đồ ở Phụ lục A = **18 biểu đồ**.

---

### 2.6. Kiến trúc tổng thể (Mục 2.3.4, Hình 2.20, Bảng 2.7)

- Web (React/Vite) → **API Gateway :8080** → 8 dịch vụ.
- **Đồng bộ:** HTTP REST qua Gateway và các tuyến nội bộ có `X-Service-Key`.
- **Bất đồng bộ:** RabbitMQ với `/cinema-public` và `/cinema-private`, kết hợp Outbox/Inbox.
- **API Gateway pattern:** một điểm vào duy nhất; định tuyến, chặn `/internal/*`, gộp báo cáo. Ưu điểm: client đơn giản, che cấu trúc bên trong. Nhược điểm: Gateway có thể thành điểm lỗi duy nhất và nút thắt cổ chai.

| Dịch vụ | Cổng | Lưu trữ đi kèm |
|---|---|---|
| notification | 8081 | notification_db |
| ai | 8082 | ai_db (pgvector), ai-redis, ai-embedding, neo4j |
| review | 8083 | review_db |
| identity | 8084 | identity_db, identity-redis |
| catalog | 8085 | catalog_db |
| cinema | 8086 | cinema_db |
| booking | 8087 | booking_db |
| payment | 8088 | payment_db |

---

## Câu hỏi tự kiểm tra Chương 1–2 (trả lời thành lời)

1. Vì sao chọn microservices? Cái giá phải trả là gì?
2. Vẽ máy trạng thái ghế, đơn, thanh toán, vé.
3. Aggregation khác Composition thế nào? Lấy ví dụ trong đồ án.
4. Vì sao giữa các dịch vụ không có khóa ngoại? Vậy làm sao bảo đảm `film_id` trong đơn là hợp lệ?
5. Snapshot là gì, dùng ở đâu?
6. Kể 6 biểu đồ tuần tự chính và các bước của Hình 2.15.
7. RAG, KG, Function Calling, ReAct: mỗi thứ giải quyết vấn đề gì?
8. JWT, bcrypt, HMAC-SHA512 khác nhau thế nào (băm, ký, mã hóa)?

→ Câu hỏi phản biện liên quan: `docs/phan-bien-2026-12-20.md`, mục B, C, E.
