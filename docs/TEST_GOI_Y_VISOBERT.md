# Tự kiểm tra gợi ý phim bằng ViSoBERT

Dữ liệu demo ngày 13/12/2026 có 45 bình luận của 12 tài khoản “Khán giả demo”. Mỗi lần gửi chỉ có nội dung bình luận. Worker đọc nội dung, chạy ViSoBERT và lưu kết quả. Phần trăm trên trang chủ là số nhận xét tích cực chia cho số nhận xét hợp lệ. Điểm mô hình ở trang quản trị là xác suất của nhãn được chọn cho một nhận xét.

## 1. Kiểm tra trang chủ và chatbot

1. Mở [trang chủ](http://127.0.0.1:5173/), cuộn xuống **Phim được đánh giá tích cực**. Chọn **CGV Crescent Mall** và ngày **14/12/2026**.
2. Đối chiếu danh sách bên dưới với [API theo rạp và ngày](http://127.0.0.1:5173/api/films/positive-trending?theater_id=2&show_date=2026-12-14). Kết quả ban đầu được ghi nhận sau khi worker chạy xong.

   | Phim | Tích cực | Trung lập | Tiêu cực | Tỷ lệ hiển thị |
   |---|---:|---:|---:|---:|
   | Kung Fu Panda 4 | 6 | 6 | 0 | 50% |
   | Toy Story | 5 | 6 | 1 | 42% |
   | Godzilla x Kong: Đế Chế Mới | 2 | 9 | 1 | 17% |

3. [Đăng nhập](http://127.0.0.1:5173/login) bằng tài khoản khách hàng. Mở **Hỏi trợ lý**, tạo cuộc trò chuyện mới, mở **Bộ lọc**, chọn lại rạp và ngày như trên, để trống phim. Hỏi “Phim nào được khán giả đánh giá tích cực nhất?”. Kết quả đã kiểm tra là **Kung Fu Panda 4**, 6/12 tích cực. Cách diễn đạt có thể thay đổi.
4. Trên trang chủ, đổi sang **BHD Star Bitexco**, giữ nguyên ngày. Còn Kung Fu Panda 4 và Toy Story vì Godzilla x Kong không có suất phù hợp tại rạp này.

## 2. Tự đưa Aladdin vào danh sách

Chọn **Tất cả rạp** và bỏ lọc ngày trước khi kiểm tra. Aladdin không có suất ở CGV Crescent Mall vào ngày 14/12. Bạn có thể dùng cửa sổ thường cho tài khoản khách và cửa sổ riêng tư cho tài khoản quản trị.

1. Mở [thống kê Aladdin](http://127.0.0.1:5173/api/films/6/sentiment-summary). Ban đầu có 5 tích cực, 4 trung lập, tổng 9 và `eligible=false`. Ngưỡng là 10 nhận xét hợp lệ trong 30 ngày.
2. Dùng tài khoản chưa nhận xét phim này, chẳng hạn `fe_user`. Vào [Aladdin](http://127.0.0.1:5173/movie/6), nhập “Phim rất hay, nhạc phim tuyệt vời, mình rất thích!” rồi bấm **Gửi đánh giá**.
3. Chờ worker xử lý rồi tải lại thống kê và trang chủ. Khi `pending=0`, tổng là 10 và `eligible=true`. Với câu trên, ViSoBERT đã dự đoán tích cực khi thử riêng, nên tỷ lệ dự kiến là 6/10, tức 60%.
4. Đăng nhập bằng `fe_admin`, mở [Nhận xét người dùng](http://127.0.0.1:5173/admin/reviews), lọc **Mã phim** bằng **6**. Kiểm tra nội dung, nhãn, điểm và phiên bản `visobert-film-silver:s42:70c1e91b846e`.
5. Quay lại tài khoản vừa viết, sửa chính nhận xét đó thành “Phim quá tệ, xem rất chán và phí tiền.” rồi bấm **Lưu chỉnh sửa**. Chờ xử lý xong và tải lại. Dự kiến nhãn đổi thành tiêu cực và tỷ lệ còn 5/10, tức 50%. Tổng vẫn là 10. Mô hình có thể phân loại khác kỳ vọng với câu tự viết.
6. Để lặp lại, xóa riêng nhận xét bạn vừa tạo. Tổng sẽ về 9 và Aladdin biến mất khỏi danh sách sau khi tải lại.

## Chạy lại sau khi tắt Docker

Từ thư mục gốc của dự án trên máy đã có dữ liệu và mô hình, chạy lệnh sau để giữ ViSoBERT làm mô hình duy nhất cho worker.

```powershell
docker compose --env-file .env.microservices -f compose.yml -f compose.review-visobert.yml up -d --wait
```

Các bình luận đã lưu trong cơ sở dữ liệu. Lệnh `python scripts/dev/seed_sentiment_demo.py` chỉ cần khi muốn bổ sung lại các bình luận mẫu bị thiếu trên bộ phim demo này. Giữ tệp tài khoản riêng `.local/runtime/sentiment-demo-users.json` để dùng lại đúng 12 người viết. Nếu mất tệp, script sẽ tạo nhóm người viết mới. Tài khoản đăng nhập web có sẵn trên máy ở `.local/runtime/fe-demo-access.json`. Không chia sẻ hai tệp này.

Lịch chiếu demo hiện có đến hết 31/12/2026. Khi đổi ngày, hãy kiểm tra lại suất chiếu tại rạp đã chọn. Danh sách được xếp hạng theo cận dưới Wilson và có thể bao gồm phim có tỷ lệ tích cực thấp nếu đủ số nhận xét và còn suất.
