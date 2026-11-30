# RAG pilot cho issue #86 — 30/11/2026

Bộ pilot gồm 24 câu do AI soạn, với 16 câu có đáp án dự kiến, 6 câu thiếu căn cứ và 2 câu cần hỏi lại. Tất cả nhãn đang chờ người duyệt. Ba tài liệu nguồn là bản chờ duyệt được nạp vào SQLite trong bộ nhớ chỉ để chạy pilot. [Bộ câu hỏi](../../pipelines/knowledge/rag-issue-86-pilot-v1.jsonl) · [Manifest nguồn](../../pipelines/knowledge/snapshot/manifest.json) · [Issue #86](https://github.com/thehung1406/Cinema_Booking/issues/86)

## Kết quả sinh câu trả lời

Các cột phản ánh trạng thái kỹ thuật, dùng tổng số câu dự kiến của mỗi nhóm làm mẫu số và giữ các ca lỗi trong mẫu số. Độ đúng, mức đủ căn cứ và độ chính xác của trích dẫn đang chờ người chấm.

| Cấu hình | Chạy xong | Có trả lời trong 16 câu | Báo thiếu căn cứ trong 6 câu | Hỏi lại trong 2 câu | Lỗi kỹ thuật |
| --- | ---: | ---: | ---: | ---: | ---: |
| BM25 | 19/24 | 8/16 | 5/6 | 0/2 | 5 |
| BM25 + Neo4j | 22/24 | 10/16 | 6/6 | 0/2 | 2 |

Cả hai câu cần hỏi lại nhận phản hồi báo thiếu căn cứ ở cả hai cấu hình. Các mã lỗi kỹ thuật được lưu cùng trace của từng ca.

- BM25 gặp lỗi ở `I86-F01` (ReadTimeout), `I86-F06` (ReadTimeout), `I86-F08` (ReadTimeout), `I86-B04` (ReadTimeout), `I86-F09` (ReadTimeout).
- BM25 + Neo4j gặp lỗi ở `I86-F06` (ReadTimeout), `I86-F08` (ReadTimeout).

## Kiểm tra truy xuất riêng

Sau khi làm nóng Neo4j, phép đo riêng bằng `evaluate_rag.py` cho Recall@3 là 0,5625 và 0,5625 theo thứ tự BM25 rồi BM25 + Neo4j. Hai lần thử trước đó dừng nhánh Neo4j do timeout lúc truy vấn chưa được làm nóng. Kết quả truy xuất đo khớp nguồn kỳ vọng do AI đề xuất.

## Tái lập và chấm

- Commit đo `601cad2344821b573337478258f583f7df895b40`. SHA-256 bộ đề lúc đo `b7f42e22b4348fa08acd698698236ee9a7217690b851444290686ea316989399`. Sau khi rà lại, `text_contains` của `I86-F03` được rút gọn để nằm trọn trong một chunk 1200 ký tự không gãy dòng PDF (SHA-256 mới `39226d02f80d26ccd9ad7723c198a25617d3c6c6396793bb63ce5fae7b6b7a70`); Recall@3 của BM25 vẫn giữ `0,5625` và chưa chạy lại hai lượt Ollama/Neo4j.
- Qwen3:4B qua Ollama 0.40.14, digest `359d7dd4bcdab3d86b87d73ac27966f4dbb9f5efdfcc75d34a8764a09474fae7`, cùng corpus và tối đa ba đoạn truy xuất. Neo4j release `2a11f6834bd478155ce4eb8b579b8853cada33280720de7b55199cfb4f102e1d`.
- Hai lượt dùng `benchmark_rag_answers.py` với chiến lược BM25 và BM25 + Neo4j. Các tệp `run.json`, `traces/` và `human-review.csv` được lưu tại `.local/issue-86/generation-bm25` và `.local/issue-86/generation-bm25-graph` trong worktree chạy đo. SHA-256 của các trace khớp với phiếu chấm. Hiện có 0 dòng được chấm ở mỗi lượt. Khi chấm, giữ các dòng lỗi kỹ thuật ở trạng thái chưa chấm.
- Lượt độc lập của issue cần bộ đề mới do người dùng chốt, corpus đã duyệt và điểm chấm của người. [Quy trình chấm câu trả lời RAG](../AI_HUMAN_REVIEW.md#chấm-câu-trả-lời-rag).
