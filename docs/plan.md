# Kế hoạch đồ án / Thesis plan

Trạng thái / Status: nháp / draft

> Lập từ sản phẩm và mã nguồn hiện có (`from existing work`). Đợt 1 tập trung hoàn thiện phần `docs` theo kiến trúc 8 microservices (`#113`–`#120`); Chương 3, Chương 4, Chương 5 và Kết luận thực hiện ở đợt 2.

## Chuỗi luận điểm / Claim chain

Trạng thái / State: `have`, `partial`, `missing`. Ghi `post hoc` cho ngưỡng đặt sau khi đo.
Mark a threshold set after measuring as `post hoc`.

| Mục tiêu / Objective | Yêu cầu / Requirement | Artifact | Đánh giá, bằng chứng / Evaluation, evidence | Mục / Section | Trạng thái / State |
|---|---|---|---|---|---|
| `O1` Đặt vé trực tuyến, giữ ghế tạm thời bằng Redis Lua và thanh toán VNPay sandbox chống cấp trùng vé | `R1` Thời hạn giữ ghế `600s`; chống đặt trùng ghế; IPN/Return idempotent (`[MISSING: ngưỡng tải đồng thời & căn cứ nếu báo cáo hiệu năng]`) | `A1` `services/{booking,payment,catalog,cinema,notification}-service`, `gateway/`, `apps/web/` (đang hoàn thiện chuyển tiếp `#115`–`#120` từ nền M10) | `tmp/microservices-tests.xml` (`638` tests / `632` testcases trên nền M10 ngày 30/11/2026); cần chạy lại sau khi hoàn tất `#115`–`#120` và bổ sung kiểm thử đồng thời | Chương 1, Chương 2, Chương 6 | `partial` |
| `O2` Quản trị rạp, xác thực/phân quyền RBAC và tài khoản (`UC01`–`UC05`, `UC07`, `UC09`–`UC10`, `UC13`–`UC14`) | `R2` RBAC 4 vai trò; JWT + rotating refresh cookie; khóa tài khoản thu hồi phiên; bỏ `UC08` bán vé tại quầy; hoàn thiện API `UC13` theo issue `#124` | `A2` `services/identity-service`, `gateway/app/routing.py`, `apps/web` (chờ triển khai issue `#124`) | `tests/contracts/`, `gateway/tests`, `tmp/microservices-tests.xml`; phần API sửa hồ sơ/đổi mật khẩu `UC13` theo dõi ở `#124` | Chương 2, Chương 6 | `partial` |
| `O3` Phân tích cảm xúc đánh giá phim tiếng Việt (`tích cực`, `trung lập`, `tiêu cực`) và kiểm duyệt đánh giá | `R3` Có Use Case đánh giá (`UC16`) và kiểm duyệt (`UC08`); so sánh TF-IDF + LR và 5 mô hình Transformer bằng Macro-F1 (`[MISSING: căn cứ ngưỡng chấp nhận nếu đặt ngưỡng]`) | `A3` `services/review-service`, `pipelines/ml/`, `pipelines/models/sentiment-demo/`, `docs/reports/AI_GVHD_4_DATASET_2026-11-04.md` | Có báo cáo thực nghiệm trong `docs/reports/`, cần tổng hợp thành Chương 3 ở đợt 2 | Chương 1, Chương 2, Chương 3 *(làm sau)*, Chương 6 | `partial` (Chương 3: `missing`) |
| `O4` Trợ lý AI hội thoại kết hợp RAG tài liệu đã duyệt và API nghiệp vụ kèm nguồn trích dẫn | `R4` Trả lời có citation kiểm chứng từ `ai_documents` đã duyệt, từ chối khi thiếu căn cứ, tra cứu thời gian thực qua private APIs | `A4` `services/ai-service`, `pipelines/knowledge/`, `docs/AI.md` | Pilot 24 câu phát triển trong `docs/AI.md`; `[MISSING: tập gold độc lập do người chấm duyệt]` | Chương 1, Chương 2, Chương 4 *(làm sau)*, Chương 6 | `partial` (Chương 4: `missing`) |

## Phạm vi không làm / Out of scope

- Bán vé và in vé trực tiếp tại quầy (đã loại bỏ khỏi hệ thống; chỉ giữ tra cứu đơn trực tuyến và check-in vé điện tử tại rạp ở `UC09`).
- Hoàn tiền, xử lý khiếu nại phức tạp, khuyến mại và chương trình khách hàng thân thiết (đã loại trừ tại mục `2.1.2`).
- Triển khai CD tự động lên máy chủ production, HA cluster và TLS/mTLS nội bộ (chỉ chạy thử cục bộ bằng Docker Compose và CI trên GitHub Actions).
- Đợt viết sau: `Chương 3`, `Chương 4`, `Chương 5`, `Kết luận và hướng phát triển`.

## Artifact

| Mã / ID | Loại / Type | Vị trí, phiên bản / Location, version |
|---|---|---|
| `A1` | Dịch vụ đặt vé, thanh toán, danh mục, rạp, thông báo & gateway | `services/{booking,payment,catalog,cinema,notification}-service`, `gateway/`, `apps/web/` (commit `cc25749`, đang hoàn thiện `#115`–`#120`) |
| `A2` | Dịch vụ định danh & phân quyền RBAC | `services/identity-service/`, `gateway/app/routing.py`, `apps/web/`, GitHub issue `#124` |
| `A3` | Dịch vụ đánh giá & pipeline phân tích cảm xúc | `services/review-service/`, `pipelines/ml/`, `pipelines/models/sentiment-demo/`, `docs/reports/` |
| `A4` | Dịch vụ trợ lý AI RAG & kho tri thức | `services/ai-service/`, `pipelines/knowledge/`, `docs/AI.md` |
| `A5` | Nguồn vẽ hình sạch & bản thảo đồ án | `docs/diagrams/render_thesis_figures.py`, `docs/images/thesis/`, `docs/Cinema Booking.docx` |

## Còn thiếu / Gaps

| Cần gì / What is needed | Lấy từ đâu / Where from | Thuộc mục / For section |
|---|---|---|
| Hoàn tất mã nguồn cho các issue mở `#112`, `#115`–`#120` và `#124` (`UC13`), sau đó chạy lại bộ kiểm thử hồi quy `compose.migration-tests.yml` trên 8 services | Nhánh phát triển của sinh viên | Toàn bộ hệ thống & Chương 6 |
| Sinh viên tự điền các mục `[MISSING]` trong `.docx`: bảng phân chia công việc, kiểm tra `KHOA CÔNG NGHỆ THÔNG TIN 1` vs mã SV `B22DCVT...`, trích dẫn IEEE `[n]` & danh mục `Tài liệu tham khảo`, kiểm thử đồng thời/UAT | Sinh viên | Phần đầu, Lời mở đầu, Chương 1, Chương 6, Tài liệu tham khảo |
| Sinh viên tự xác nhận cột `verified` trong `evidence/claims.csv`, cột cuối trong `docs/ai-log.md` và cột quyết định trong `docs/gate-record.md` | Sinh viên | Quản lý bằng chứng |
| *(Đợt sau)* Nội dung Chương 3 (thực nghiệm cảm xúc), Chương 4 (RAG & tập gold độc lập), Chương 5 (cấu trúc mã nguồn), Kết luận & đối chiếu Tóm tắt – Kết luận, và tự ký `docs/sign-off.md` | `docs/reports/`, `docs/AI.md`, mã nguồn `services/` | Chương 3, 4, 5, Kết luận |

## Độ dài / Length

Giới hạn / Limit: tối thiểu / minimum —, tối đa / maximum — trang / pages (nguồn / source: `[MISSING: hỏi quy định chính thức từ Khoa CNTT1 / GVHD]`)

| Chương / Chapter | Số trang dự kiến / Planned pages |
|---|---|
| Lời mở đầu | |
| Chương 1. Tổng quan và cơ sở lý thuyết | |
| Chương 2. Phân tích yêu cầu và thiết kế kiến trúc | |
| Chương 3. Thực nghiệm phân tích cảm xúc đánh giá *(làm sau)* | |
| Chương 4. Xây dựng cơ sở tri thức và trợ lý AI RAG *(làm sau)* | |
| Chương 5. Cấu trúc mã nguồn và luồng hoạt động *(làm sau)* | |
| Chương 6. Cài đặt, triển khai và chạy thử hệ thống | |
| Kết luận và hướng phát triển *(làm sau)* | |

## Thứ tự và mốc / Order and milestones

| Mốc / Milestone | Ngày / Date | Gặp giảng viên / Advisor meeting |
|---|---|---|
| Gói 0–4 — Hoàn tất đồng bộ `.docx` theo 8 microservices, thay ảnh sạch, cập nhật `plan.md`/`decisions.md`/`claims.csv`/`ai-log.md` & tạo `#124` | `2026-12-01` (đã thực hiện bản nháp; chờ SV điền `[MISSING]` & xuất PDF kiểm tra 100%) | `[MISSING: lịch gặp GVHD]` |
| Đợt giữa — Hoàn thiện code `#115`–`#120`, `#124` và chạy lại regression trên 8 microservices | `[MISSING: ngày hoàn thành code]` | |
| Đợt sau — Viết Chương 3, 4, 5, Kết luận, rà toàn văn phiên mới (`/bachelor-thesis-review`) và tự ký `docs/sign-off.md` | `[MISSING: hạn nộp]` | |

## Quyết định của giảng viên / Advisor's decision

Sinh viên tự ghi. Công cụ AI không ghi thay.
The student records this. An AI tool must not write it.
