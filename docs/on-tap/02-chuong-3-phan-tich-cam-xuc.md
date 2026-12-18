# Ôn tập Chương 3: Phân tích cảm xúc đánh giá phim bằng học sâu

> Đối chiếu: `docs/Cinema Booking.docx` (16/12/2026). Người phụ trách chính: **Nguyễn Quang Vũ**. Hùng cần nói được Mục 1, 6, 8 ở mức tổng quan.
> Bằng chứng gốc: `docs/reports/evidence/2026-11-04-four-vi/`, `docs/reports/evidence/2026-11-04/bank-ablation/`.

---

## 1. Bài toán và mục tiêu (Mục 3.1)

- **Đầu vào:** một bình luận phim tiếng Việt. **Đầu ra:** một nhãn trong {negative, neutral, positive}. Đây là bài toán **phân loại văn bản đa lớp**.
- **Vì sao cần:** bình luận nhiều thì đọc thủ công mất thời gian; cần nắm phản hồi chung và phát hiện sớm nhận xét tiêu cực.
- **Ba mục tiêu thực nghiệm (`B521`):**
  1. quy trình chuẩn bị dữ liệu và huấn luyện thống nhất, có kiểm soát rò rỉ;
  2. đánh giá 6 mô hình trên 3 bộ công khai bằng tập test độc lập;
  3. đối chiếu trên miền phim với nhãn giám sát yếu để xem đã đủ tốt để triển khai chưa.

---

## 2. Dữ liệu (Mục 3.2, Bảng 3.1)

| Bộ | Số lớp | Nguồn nhãn | train / val / test | Ghi chú |
|---|---|---|---|---|
| UTS2017 Bank | 3 | Nhà phát hành | 1.543 / 272 / 494 | neutral rất ít: 31/2.309 = 1,3%; test có 8 câu neutral; val có 3 |
| UIT-ViSFD GENERAL [6] | 3 | Tác giả gán (khía cạnh GENERAL) | 4.852 / 688 / 1.381 | neutral 5,9%; test có 83 câu neutral |
| Shopee Reviews | **2** | Nhà phát hành (bỏ 1.348 mẫu tăng cường không dấu) | 6.719 / 1.440 / 1.440 | Không gộp kết quả với các bộ 3 lớp |
| ViMovieABSA [7] (phim) | 3 | Train: 426 nhãn **AI silver** chưa duyệt; val/pilot: **1 người** gán | 426 / 36 / 100 | Pilot đã dùng khi phát triển → **không** phải test độc lập |

**Lý thuyết cần nắm:**
- **Train / validation / test:** train để học; validation để chọn mô hình, checkpoint, siêu tham số; test chỉ dùng **một lần** ở cuối để báo cáo. Dùng test để chọn lựa thì điểm báo cáo sẽ lạc quan.
- **Rò rỉ dữ liệu (data leakage):** thông tin của tập test lọt vào tập train, ví dụ câu gần trùng nằm ở cả hai tập. Mô hình chỉ "nhớ" lại câu đã thấy, nên điểm cao giả tạo.
  - Cách nhóm xử lý: dùng `SequenceMatcher` (so khớp chuỗi theo tỷ lệ ký tự giống nhau) để loại câu train có độ giống ≥ 0,88 với câu val hoặc test; áp cùng ngưỡng giữa val và test. Với Shopee: gom các câu trùng hoặc gần trùng *trước* rồi mới chia 70/15/15 (seed 42).
- **Giám sát yếu (weak supervision):** nhãn được tạo tự động (ở đây bằng mô hình ngôn ngữ), rẻ nhưng nhiễu. "Silver" là nhãn chưa được người kiểm tra, khác với "gold" là nhãn đã được người duyệt.
- ViMovieABSA: giữ 426 mẫu (140 neg / 161 neu / 125 pos) có `reviewer = null`, loại 25 mẫu `needs_context` và 11 mẫu `not_film_review`. Pilot gồm 50 neg / 27 neu / 23 pos, được gán **mà không xem gợi ý của AI**.

**Phân bố độ dài (Hình 3.2, 3.3):** trung vị Bank 15–18 từ, ViSFD 30, phim 18,5–21. Sau khi tách từ con (subword), P95 trên bộ công khai là 72–111 token, tỷ lệ bị cắt < 0,8%; trên phim P95 là 138–191 token, bị cắt 1,4–2,8%. Vì vậy chọn **max_length = 256** là đủ, và tiết kiệm VRAM.

---

## 3. Các mô hình (Mục 3.3)

### 3.1. Lý thuyết Transformer encoder (Hình 3.4), phải giải thích được
1. **Tokenizer** cắt văn bản thành các token con (subword: BPE/SentencePiece) → ra **Token IDs** và **Attention Mask** (đánh dấu token thật và token đệm).
2. **Embedding:** mỗi token thành một véc-tơ H chiều (768 hoặc 384), cộng thêm **mã hóa vị trí** (positional encoding).
3. **12 tầng Encoder**, mỗi tầng gồm:
   - **Multi-Head Self-Attention:** mỗi token "nhìn" mọi token khác để lấy ngữ cảnh. Attention(Q,K,V) = softmax(QKᵀ/√dₖ)·V. 12 đầu chú ý × dₖ = 64 = 768.
   - **FFN:** 768 → 3.072 → 768, hàm kích hoạt GELU.
   - **Kết nối dư (residual) + LayerNorm** sau mỗi khối, giúp huấn luyện mạng sâu ổn định.
4. **Đầu phân loại:** lấy véc-tơ của token đầu câu (`<s>` hoặc `[CLS]`) → Dropout → Dense + Tanh → Dropout → Linear(768 → C) → **softmax** ra xác suất từng lớp.
5. **Hàm mất mát Cross-Entropy:** −log(xác suất của lớp đúng).

### 3.2. Khác nhau giữa 5 Transformer
| Mô hình | Họ | Tham số | Điểm riêng |
|---|---|---|---|
| PhoBERT-base | RoBERTa | 135,0 triệu | Từ điển 64.001; **cần tách từ VnCoreNLP** trước |
| ViSoBERT | XLM-RoBERTa | 97,6 triệu | Tiền huấn luyện trên **mạng xã hội** tiếng Việt |
| ViDeBERTa-xsmall | DeBERTaV3 | 70,8 triệu | H = 384, 6 đầu; **disentangled attention** (tách nội dung và vị trí tương đối) |
| mBERT-cased | BERT | 177,9 triệu | Đa ngôn ngữ; có `token_type_embeddings`; BertPooler |
| XLM-R-base | XLM-RoBERTa | 278,0 triệu | Đa ngôn ngữ; từ điển 250.002 nên phần lớn tham số nằm ở tầng embedding |

- **RoBERTa khác BERT:** bỏ tác vụ dự đoán câu kế tiếp (NSP), mask động, huấn luyện trên nhiều dữ liệu hơn và lâu hơn.
- **DeBERTa:** mỗi token có hai véc-tơ (nội dung, vị trí), và attention tính riêng các tương tác nội dung–nội dung, nội dung–vị trí.

### 3.3. Mô hình đối chứng TF-IDF + Logistic Regression
- **TF-IDF:** trọng số = tần suất trong câu × log(độ hiếm trên toàn kho). Từ xuất hiện ở mọi câu thì trọng số thấp.
- **char n-gram 2–5:** cắt chuỗi thành các cụm 2 đến 5 ký tự. Bền với lỗi chính tả, viết tắt, thiếu dấu; không cần tách từ.
- **Logistic Regression:** mô hình tuyến tính + softmax. `class_weight = balanced` tăng trọng số cho lớp ít mẫu. `lbfgs` là thuật toán tối ưu. **C** là nghịch đảo của mức điều chuẩn (C nhỏ thì điều chuẩn mạnh); chọn C ∈ {0,25; 1; 4} theo Macro-F1 trên val.
- Số đặc trưng: 49.971 (phim) đến ~203.090 (Shopee). Lưu ý quyển đang ghi cận trên là 179.462 → cần sửa (xem file phản biện, mục A4).
- **Vì sao cần đối chứng:** để biết mô hình lớn có *thật sự* đáng dùng hay không. Kết quả ở miền phim cho thấy mô hình đơn giản này lại ngang hoặc nhỉnh hơn.

### 3.4. Cấu hình huấn luyện (`B561`, Bảng 3.2)
- 24 lượt = 6 mô hình × 4 bộ, **seed = 42**; GPU RTX 5060 Laptop 8 GiB; PyTorch 2.10.0+cu128; Transformers 4.57.1.
- Transformer: **3 epoch, AdamW, LR 2×10⁻⁵**, weight_decay 0, lịch LR giảm tuyến tính, warmup 0, max_len 256, **batch 4 × gradient accumulation 2 = 8**, FP16, không trọng số lớp.
- **Lý thuyết:**
  - **AdamW:** Adam với weight decay tách rời.
  - **Gradient accumulation:** cộng dồn gradient qua 2 lô nhỏ rồi mới cập nhật, tương đương lô 8 nhưng tốn ít VRAM.
  - **FP16 (mixed precision):** tính bằng số 16-bit cho nhanh và nhẹ.
  - **Seed:** cố định để kết quả tái lập được.
- **Chọn mô hình:** checkpoint tốt nhất theo **Macro-F1 trên val**; đóng băng cả 24 mô hình rồi mới chạy test **một lần**; không chỉnh gì theo điểm test (`B563`).
- **Mã nguồn (Bảng 3.3):** `pipelines/ml/data.py`, `dataset_audit.py`, `tokenization_audit.py` → `train_sentiment.py` → `scripts/ai/run_four_comparison.py`, `benchmark.py`, `export_evidence.py` → `review-service/.../predictor.py`, `worker.py`.

---

## 4. Độ đo (Mục 3.3, `B564`), phải tự tính được

- **Precision** = TP / (TP + FP): trong số câu mô hình đoán là lớp X, bao nhiêu câu đúng.
- **Recall** = TP / (TP + FN): trong số câu thật sự thuộc lớp X, mô hình bắt được bao nhiêu.
- **F1** = 2PR / (P + R): trung bình điều hòa của P và R.
- **Macro-F1** = trung bình cộng F1 của các lớp, **mỗi lớp nặng như nhau**. Lớp nhỏ như neutral có ảnh hưởng ngang lớp lớn.
- **Accuracy** = số câu đúng / tổng số câu. Bị lớp đông mẫu chi phối.
- **Ví dụ Bank:** F1(neu) = 0, còn neg và pos khoảng 0,96 → Macro-F1 ≈ (0,96 + 0 + 0,96)/3 ≈ 0,64, trong khi Accuracy vẫn 95%. Đây là lý do chọn Macro-F1.
- **Ma trận nhầm lẫn:** hàng là nhãn thật, cột là nhãn dự đoán. Recall của một lớp = ô trên đường chéo / tổng hàng.
- **Bootstrap 95%:** lấy mẫu lại có hoàn lại 1.000 lần, tính Macro-F1 mỗi lần, lấy phân vị 2,5% và 97,5%. "Theo họ văn bản" (99 họ) nghĩa là lấy mẫu theo nhóm câu gần giống nhau, để các câu gần trùng không làm khoảng tin cậy hẹp giả tạo. **Hai khoảng chồng lấn thì chưa kết luận được mô hình nào hơn.**

---

## 5. Kết quả (Mục 3.4)

### 5.1. Ba bộ công khai, tập test độc lập (Bảng 3.4)
| Mô hình | Bank M-F1 | Bank Acc | ViSFD M-F1 | Shopee M-F1 |
|---|---|---|---|---|
| **ViSoBERT** | **0,6403** | 95,34% | **0,8645** | **0,9594** |
| XLM-R | 0,6298 | 93,93% | 0,8355 | 0,9515 |
| PhoBERT | 0,6178 | 92,31% | 0,8040 | 0,9424 |
| mBERT | 0,6160 | 91,90% | 0,7920 | 0,9338 |
| TF-IDF + LR | 0,6117 | 91,50% | 0,7699 | 0,9305 |
| ViDeBERTa | 0,5501 | 82,79% | 0,5830 | 0,8921 |

**Nhận xét cần nói được:**
- ViSoBERT dẫn đầu cả ba bộ. Giả thuyết: ngữ liệu tiền huấn luyện (mạng xã hội) gần với bình luận ngắn và khẩu ngữ. Đây là **giả thuyết**, chưa chứng minh.
- Ba mô hình đầu vượt LR, rõ nhất trên ViSFD (+0,0341 đến +0,0946).
- ViDeBERTa thua cả LR. Giả thuyết: mô hình nhỏ, 3 epoch với LR cố định chưa đủ để hội tụ.

### 5.2. F1 theo lớp (Bảng 3.5)
- **Bank:** cả 6 mô hình có F1(neu) = **0** (train chỉ có 20 câu neutral, 1,30%).
- **ViSFD:** ViSoBERT F1(neu) = **0,6747** (đúng 56/83), XLM-R 0,5985, PhoBERT 0,5600; ViDeBERTa = 0.
- **Ma trận ViSFD của ViSoBERT (Bảng 3.7):** recall neg 95,2%, pos 97,2%; neutral bị nhầm sang pos 19 câu, sang neg 8 câu.

### 5.3. Đường cong val theo epoch (Hình 3.6)
- Bộ lớn: hội tụ ngay ở epoch 1–2.
- Bộ phim (val chỉ 36 câu): dao động mạnh (PhoBERT 0,616 → 0,581; XLM-R 0,240 → 0,183). Đây là dấu hiệu **quá khớp (overfitting)** khi tinh chỉnh mô hình lớn trên dữ liệu nhỏ và nhiễu.

### 5.4. Miền phim, pilot n = 100 (Bảng 3.6, 3.8)
| Mô hình | val (36) | pilot M-F1 | pilot Acc |
|---|---|---|---|
| **TF-IDF + LR** | 0,6054 | **0,5150** | 53% |
| ViSoBERT | 0,6010 | 0,4994 | 50% |
| PhoBERT | 0,6160 | 0,4229 | 45% |
| ViDeBERTa | 0,3321 | 0,2829 | 39% |
| mBERT | 0,3788 | 0,2180 | 24% |
| XLM-R | 0,2400 | 0,1947 | 27% |

- **Thứ hạng đảo ngược** so với bộ công khai; XLM-R và ViDeBERTa có F1(pos) = 0.
- Bootstrap: LR [0,4148; 0,6077] · ViSoBERT [0,3940; 0,5790] · PhoBERT [0,3440; 0,5391] → **chồng lấn**, chưa kết luận được.
- PhoBERT: val 0,6160 nhưng pilot 0,4229, cho thấy chọn checkpoint trên val 36 câu không đáng tin.
- ViSoBERT nhầm **22/50** câu negative thành neutral.
- **Không tách được nguyên nhân:** miền dữ liệu khác, quy mô khác, cách gán nhãn khác (`B599`).

### 5.5. Ba seed và ablation trên Bank val (Bảng 3.9, Hình 3.8)
- **Lý thuyết:** đổi seed thì khởi tạo đầu phân loại, thứ tự dữ liệu và dropout đều đổi, nên điểm dao động. Chạy nhiều seed để biết chênh lệch giữa các mô hình có lớn hơn dao động ngẫu nhiên hay không. **Ablation** là thay đúng một yếu tố để xem yếu tố đó có tác dụng không.
- ViSoBERT 0,6579 ± 0,0015 (cao nhất, ổn định nhất); XLM-R 0,6511; PhoBERT 0,6433; mBERT 0,6410; LR 0,6333 ± 0 (tất định); ViDeBERTa 0,5925 ± 0,0062.
- Ablation ViSoBERT: LR 1×10⁻⁵ cho −0,0025; sqrt-balanced (w_neu = 5,80) cho −0,0016. **Neutral vẫn bằng 0** → nút thắt là thiếu dữ liệu neutral, không phải siêu tham số.
- ⚠️ ViDeBERTa: 0,5671 (seed 42, Bảng 3.4) không khớp với 0,5925 ± 0,0062 (3 seed). Phải tìm lại nguyên nhân trước Chủ nhật.

---

## 6. Giới hạn và quyết định tích hợp (Mục 3.5–3.6)

**Bốn giới hạn (`B611`–`B614`):**
1. Ma trận 24 lượt mới chạy một seed; chỉ Bank có 3 seed.
2. Bank lệch lớp nặng (20 câu neutral ở train, 8 ở test).
3. Miền phim: nhãn silver, val 36, pilot 100, một người gán, chưa đo **độ đồng thuận giữa người gán (inter-annotator agreement**, ví dụ Cohen's kappa).
4. Macro-F1 tốt nhất trên pilot chỉ khoảng 0,5 → `production_promotion = false`.

**Cách tích hợp vào Review Service (`B476`, Bảng 3.3, `worker.py:35-61`):**
```
đánh giá mới hoặc sửa → review_sentiments (chờ)
  → worker lấy việc bằng FOR UPDATE SKIP LOCKED
  → LR dự đoán → nếu max(prob) < 0,65 (chọn tay) → gọi ViSoBERT
       → chỉ nhận ViSoBERT nếu xác suất lớn nhất của nó cao hơn
  → gán nhãn argmax, lưu kèm phân phối xác suất và model_version
```
- **`FOR UPDATE SKIP LOCKED`:** nhiều worker cùng lấy việc mà không đợi nhau; dòng đang bị worker khác khóa thì bỏ qua.
- **Vì sao LR chạy trước:** nhanh, nhẹ, không cần GPU, trên pilot phim không kém ViSoBERT. ViSoBERT chỉ được gọi khi LR không chắc.
- Bản demo vẫn bật worker để minh họa (`compose.ai-sentiment-demo.yml`); tắt được bằng `REVIEW_SENTIMENT_BACKEND = disabled`.
- **"Phim được đánh giá tích cực"**: cần ≥ 10 nhận xét hợp lệ trong 30 ngày, xếp hạng theo **cận dưới khoảng tin cậy Wilson** (một phim 3/3 tích cực không được xếp trên phim 95/100 tích cực).

**Kết luận chương (`B616`):** ViSoBERT tốt nhất trên bộ công khai; trên miền phim chưa phân định được; cần thêm dữ liệu phim có nhiều người gán nhãn, đo độ đồng thuận, rồi so sánh lại trên một tập test độc lập.

---

## 7. Những điểm yếu bị hỏi (chi tiết ở file phản biện, mục F)

- Ngưỡng 0,65 chọn tay; chuỗi hai tầng chưa được đánh giá như một hệ thống.
- ViDeBERTa: Bảng 3.4 và 3.9 mâu thuẫn.
- Số đặc trưng TF-IDF sai cận trên.
- Pilot đã dùng khi phát triển; chỉ một người gán nhãn.
- Nhãn hiện trên giao diện nhưng mô hình chưa đủ tốt.

---

## 8. Câu hỏi tự kiểm tra

1. Vì sao dùng Macro-F1 mà không dùng Accuracy? Tính nhanh Macro-F1 khi một lớp có F1 = 0.
2. Rò rỉ dữ liệu là gì? Nhóm chống bằng cách nào? Vì sao ngưỡng là 0,88?
3. Giải thích self-attention bằng lời. 12 đầu × 64 = ?
4. PhoBERT khác ViSoBERT ở đâu? Vì sao PhoBERT phải tách từ?
5. Gradient accumulation để làm gì?
6. Vì sao trên miền phim LR lại ngang hoặc hơn ViSoBERT?
7. Bootstrap theo họ văn bản là gì? Khoảng tin cậy chồng lấn nghĩa là gì?
8. Ablation cho thấy điều gì về lớp neutral?
9. `FOR UPDATE SKIP LOCKED` dùng để làm gì trong worker?
10. Cận dưới Wilson giải quyết vấn đề gì?
