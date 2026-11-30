# Báo cáo AI với so sánh trên bốn dataset tiếng Việt

Đã hoàn tất **24/24** lượt: 5 Transformer + LR × 4 corpus tiếng Việt × **1 seed (`seed = 42`)**. Đây là so sánh **validation** phục vụ báo cáo tiến độ, **không phải final test độc lập**, không phải bốn bộ gold ba lớp và chưa hoàn tất ma trận 3 seed của plan gốc.

## Thông tin từng cột dữ liệu (cỡ mẫu, nguồn nhãn và tập đánh giá)

| Cột trong bảng | Tên tập dữ liệu | Số lớp | Nguồn nhãn (train / eval) | Cỡ mẫu (train / val / eval riêng) | Tập đánh giá & trạng thái |
| --- | --- | :---: | --- | --- | --- |
| Bank | UTS2017 Bank | 3 (`neg/neu/pos`) | Nhãn nhà phát hành (`publisher-or-human-reviewed`) | `1.543 / 272 / 494` (`val` có 3 mẫu `neutral`) | Báo điểm trên `validation`; `test` (494) còn khóa |
| ViSFD GENERAL | UIT-ViSFD (chỉ aspect `GENERAL`) | 3 (`neg/neu/pos`) | Nhãn tác giả gán (`publisher-or-human-reviewed`) | `4.852 / 688 / 1.381` (`val` có 34 mẫu `neutral`) | Báo điểm trên `validation`; `test` (1.381) còn khóa |
| Shopee | Shopee Vietnamese Product Reviews | 2 (`neg/pos`) | Nhãn nhà phát hành, chưa xác minh từng dòng (`publisher-or-human-reviewed`) | `6.719 / 1.440 / 1.440` | Báo điểm trên `validation`; `test` (1.440) còn khóa |
| Phim silver | ViMovieABSA (600 ứng viên phát triển) | 3 (`neg/neu/pos`) | **Train:** 426 nhãn **AI silver** (Qwen chưa duyệt); **Val/Pilot:** nhãn **người thật** (1 người) (`AI-silver-train-human-development-evaluation`) | `426 / 36 / 100` | Chọn cấu hình & báo điểm bảng chính trên `validation` (`n=36`); đối chiếu riêng trên `previously-consumed-development-pilot` (`n=100`, đã dùng phát triển từ trước, không phải final test) |

## Macro F1 trên tập validation (`seed = 42`, chọn epoch / `C` trên chính validation)

| Model | Bank (val n=272, 3 lớp) | ViSFD GENERAL (val n=688, 3 lớp) | Shopee (val n=1.440, 2 lớp) | Phim silver (val n=36, 3 lớp) |
| --- | ---: | ---: | ---: | ---: |
| phobert | 0.6468 | 0.8486 | 0.9521 | 0.5852 |
| visobert | 0.6571 | 0.8581 | 0.9615 | 0.6010 |
| videberta | 0.5671 | 0.5799 | 0.8845 | 0.3317 |
| mbert | 0.6443 | 0.8100 | 0.9283 | 0.4596 |
| xlmr | 0.6545 | 0.8378 | 0.9521 | 0.3962 |
| lr | 0.6333 | 0.7598 | 0.9219 | 0.6054 |

Mỗi ô là Macro F1 trên tập `validation` từ một model được fine-tune riêng ở `seed = 42`. Checkpoint theo epoch (Transformer) và tham số `C` (LR) được chọn trực tiếp bằng Macro F1 của chính tập `validation` này nên kết quả có xu hướng lạc quan hơn tập `test` chưa mở và không phải final test độc lập. Không lấy trung bình gộp giữa Shopee (2 lớp) và ba bộ 3 lớp.

## Đối chiếu miền phim trên 100 nhãn người thật (`previously-consumed-development-pilot`) kèm Bootstrap 95% CI

| Model | F1 val (`n=36`) | Khớp / 100 | F1 pilot (`n=100`) | Bootstrap 95% CI (Macro F1) | F1 neg | F1 neu | F1 pos |
| --- | ---: | ---: | ---: | :---: | ---: | ---: | ---: |
| phobert | 0.5852 | 45 | 0.4448 | `[0.3440, 0.5391]` | 0.5352 | 0.4091 | 0.3902 |
| visobert | 0.6010 | 49 | 0.4893 | `[0.3940, 0.5790]` | 0.5747 | 0.3478 | 0.5455 |
| videberta | 0.3317 | 38 | 0.2816 | `[0.2096, 0.3531]` | 0.4948 | 0.3500 | 0.0000 |
| mbert | 0.4596 | 45 | 0.4492 | `[0.3386, 0.5393]` | 0.4819 | 0.4156 | 0.4500 |
| xlmr | 0.3962 | 41 | 0.3080 | `[0.2362, 0.3730]` | 0.5333 | 0.3908 | 0.0000 |
| lr | 0.6054 | 53 | 0.5150 | `[0.4148, 0.6077]` | 0.6292 | 0.3667 | 0.5490 |
| qwen3-4b *(tham chiếu, 10/100 từ chối)* | N/A | 55 | 0.5843 | `[0.4861, 0.6673]` | 0.6000 | 0.4590 | 0.6939 |

Khoảng tin cậy dùng `text-family bootstrap, percentile 95%, seed 42` (1.000 lần lặp, 99 họ văn bản, 1 người gán nhãn: 50 negative / 27 neutral / 23 positive). Tập 100 câu này thuộc `previously-consumed-development-pilot` (đã từng đo qua các model trước), không phải final test độc lập; khoảng tin cậy chỉ mang tính mô tả có điều kiện trên mẫu pilot này. Với `qwen3-4b`, 10 câu từ chối vẫn tính sai trong chỉ số chính.

## Giới hạn phương pháp và diễn giải kết luận khớp bằng chứng

- **Giới hạn 1 seed (`seed = 42`):** Bảng 4 dataset mới chỉ chạy 1 seed nên chưa đo được độ dao động giữa các lần chạy (run-to-run variance) trên cả bốn bộ. (Đợt chạy 3 seed riêng trước đó chỉ có trên `Bank` trong `../AI_GVHD_CHECKLIST.md`, với độ lệch chuẩn Transformer `0.0015–0.0062`, không suy rộng sang ba bộ còn lại hay tập phim cỡ nhỏ.)
- **Thiên lệch chọn cấu hình trên validation:** Epoch tốt nhất (Transformer) và `C` (LR) đều được chọn trên chính tập `validation` đang báo điểm, nên không thể coi là ước lượng không thiên lệch của chất lượng trên dữ liệu mới.
- **Cỡ mẫu nhỏ và khoảng tin cậy chồng lấn ở cột `Phim silver`:** Tập `validation` chỉ có **36 nhãn người** — chênh lệch giữa `lr` (`0.6054`) và `visobert` (`0.6010`) chỉ là `0.0044` (nhỏ hơn tác động của một câu trong 36 câu). Trên `100` câu pilot, khoảng tin cậy bootstrap 95% của 4 model dẫn đầu chồng lấn rộng (`lr`: `[0.4148, 0.6077]`, `visobert`: `[0.3940, 0.5790]`, `mbert`: `[0.3386, 0.5393]`, `phobert`: `[0.3440, 0.5391]`). Vì vậy **chưa đủ cơ sở thống kê để xếp hạng hay khẳng định "model X tốt nhất"** ở miền bình luận phim tiếng Việt.
- **Xu hướng quan sát được (tránh khẳng định thắng tuyệt đối):** Trên ba bộ công khai (`Bank`, `ViSFD GENERAL`, `Shopee`) ở `seed = 42`, các encoder `visobert`, `phobert`, `xlmr` có xu hướng đạt Macro F1 validation cao hơn `lr` và `videberta`, nhưng khoảng cách giữa tốp đầu rất hẹp (ví dụ trên `Bank`: `visobert` `0.6571` vs `xlmr` `0.6545`, chênh `0.0026`, và cả 6 model đều có F1 `neutral = 0.0000` trên 3 câu neutral). Trên `Phim silver`, nhóm `lr`/`visobert`/`mbert`/`phobert` quan sát thấy khoảng tin cậy pilot cao hơn `xlmr` (`[0.2362, 0.3730]`) và `videberta` (`[0.2096, 0.3531]`), nhưng không tách biệt thống kê giữa 4 model này và chưa vượt tham chiếu `qwen3-4b` (`0.5843`, CI `[0.4861, 0.6673]`). Chưa đủ căn cứ triển khai classifier phim vào sản phẩm.

![Kết quả](evidence/2026-11-04-four-vi/four-dataset-macro-f1.png)

Cấu hình thực chạy, EDA, tokenization, confusion, per-class F1, learning curves, bootstrap pilot và lỗi theo ID nằm trong thư mục `evidence/2026-11-04-four-vi/` cùng `SHA256SUMS`. File Word cùng tên (`AI_GVHD_4_DATASET_2026-11-04.docx`) có phần Chương 3 cập nhật và Chương 4 KB/RAG từ bằng chứng đã đo cùng ngày để ghép vào quyển. Hướng dẫn tái lập và điều chỉnh phạm vi: [AI_FOUR_DATASET_COMPARISON.md](../AI_FOUR_DATASET_COMPARISON.md).
