# Cải thiện câu trả lời Cinema — 04/12/2026

Nhánh: `codex/cinema-conversational-replies`. Thay đổi chưa commit. AI service và web đã được rebuild theo yêu cầu tiếp theo của người dùng; xem kết quả bên dưới.

## Đã triển khai

- Mẫu hỏi bổ sung xưng mình–bạn, nhắc tên phim/rạp đã xác thực, hỏi từng thông tin còn thiếu.
- Mẫu lịch, giá, ghế dễ đọc hơn và không lộ mã suất trong lời trả lời; metadata và link giữ mã để chọn đúng suất.
- `ai_service.replies.INSTRUCTIONS` là nơi chỉnh giọng diễn đạt. `compose_reply()` tái sử dụng model và adapter hiện có, tối đa một lượt gọi, dùng deadline chat 16 giây và bỏ qua nếu còn dưới một giây.
- Kiểm tra nguồn, thứ tự/độ đầy đủ danh sách, giờ/ngày, định dạng và số liệu; từ chối URL, mã nội bộ và một số tuyên bố không được phép. Khi không đạt kiểm tra hoặc lỗi model, dùng mẫu dự phòng. Lịch sử lưu câu trả lời cuối cùng.
- Chọn theo giờ và thứ tự suất, chuẩn hóa giờ từ thẻ gợi ý, giữ giờ đang hỏi qua các lượt bổ sung phim/rạp/ngày; không dùng lựa chọn cũ khi phạm vi mới mơ hồ.
- Giữ nguyên schema API, thao tác đặt vé, tra đơn, chính sách/kiến thức và nhánh ReAct. Không thêm dependency hoặc đổi model.

## Kiểm chứng

Môi trường Python 3.11 riêng trong `.local/cinema-replies-venv`, PostgreSQL test riêng. Không dùng database ứng dụng để lưu hội thoại thử.

| Kiểm tra | Kết quả |
| --- | --- |
| `services/ai-service/tests/test_conversational_replies.py` | 52 qua |
| AI service và `tests/ai/test_grounding_validation.py` | 265 qua, 5 lỗi có sẵn |
| `tests/ai/test_knowledge_and_planner.py`, `test_knowledge_retrieval.py`, `test_rag_trace.py` | 15 qua |
| `git diff --check` | Qua |

Lệnh bộ AI service: `python -m pytest services/ai-service/tests tests/ai/test_grounding_validation.py --ignore=services/ai-service/tests/test_transfer.py -q`. Cần `PYTHONPATH` gồm repo và `pipelines`, cùng cấu hình database/service key test như môi trường CI. Kiểm thử chuyển dữ liệu `test_transfer.py` không chạy vì cần schema nguồn Alembic cũ riêng.

Năm lỗi API đã được chạy lại với chính module `chat.py` của HEAD trước thay đổi (`6b756ec`) và tái hiện đầy đủ:

- `test_showing_film_list_does_not_require_selected_film`: ba trường hợp đòi bỏ qua model, trái với luồng LLM-first đang có.
- `test_explicit_live_fact_request_overrides_wrong_model_tool`: hai trường hợp đòi ghi đè intent model cho giá/ghế, trong khi luồng đang có tin intent của planner.

Các kiểm thử này được giữ nguyên, không sửa logic định tuyến ngoài phạm vi kế hoạch để làm xanh suite.

Đã thử model thật theo cấu hình có sẵn với SQLite và dữ kiện owner cố định: Dune → CGV Landmark 81 → ngày mai → giá suất 14 giờ → giá suất đầu. Cả ba lượt diễn đạt được chấp nhận, chọn đúng suất 83 và 80. Thời gian toàn lượt 3,41–7,62 giây; riêng diễn đạt 2,62–3,97 giây. Đây là smoke với model thật, chưa phải kiểm thử UI/container đang chạy hay phép đo tải.

## Quyết định và giới hạn

- Làm trên nhánh riêng trong checkout hiện có, không tạo worktree; thay đổi còn tại workspace để xem diff, chưa merge/push/deploy.
- Backend giữ nguyên thứ tự và toàn bộ danh sách suất. AI không quyết định lựa chọn hoặc nút hành động; sai thứ tự/thiếu dữ kiện sẽ dùng mẫu.
- Giá và số ghế của gợi ý giữ trong thẻ backend; lời AI ở nhánh này tập trung vào giờ/định dạng để tránh tráo giá mỗi vé với tổng nhóm. Nhánh tra giá/ghế riêng vẫn có thể diễn đạt số liệu đã kiểm tra.
- Danh sách hơn 20 nguồn dùng mẫu thay vì gọi model để tránh lượt gọi khó đáp ứng giới hạn đầu ra hiện tại.
- Kiểm tra tự động không chứng minh đầy đủ tính đúng nghĩa của mọi câu AI. Lỗi mạng/timeout dùng mẫu; thời gian thực còn tùy nhà cung cấp và tải.
- Không có hạng mục nhỏ nào từ review được để lại; các lỗi có sẵn nêu trên và kiểm thử migration nằm ngoài thay đổi này.

## Rebuild và thông báo model không khả dụng

Theo yêu cầu tiếp theo, đã rebuild/recreate riêng `ai-service` và `web` trong compose project `backend`, dùng đúng env/overlay của bản đang chạy. Không chạy migration hoặc restart database/service đặt vé/thanh toán.

- Thông báo cũ “Mô hình đang bận” được dùng chung cho mọi lỗi planner. Log cũ không đủ để kết luận request trong ảnh bị quá tải, timeout hay lỗi dữ liệu trả về.
- Tăng giới hạn planner từ 5 lên 8 giây, giữ ngân sách toàn lượt 16 giây. Không thêm retry tự động hoặc đổi model.
- Log mới ghi `planner_unavailable`, loại exception, HTTP status nếu có và thời gian chờ; không ghi câu hỏi, key hay nội dung lỗi upstream.
- UI đổi sang “AI chưa phản hồi hợp lệ. Đang hiển thị dữ liệu tra cứu dự phòng.”
- Kiểm thử mới: phản hồi hợp lệ sau 6 giây được chấp nhận; các lỗi planner có log đã lọc thông tin nhạy cảm.
- Kết quả: 55 kiểm thử hội thoại qua; AI service 206 qua, 49 bỏ qua vì không bật database test; web 35 kiểm thử qua và ESLint qua. Docker build thành công cho cả hai image.
- Runtime mới xác nhận `PLANNER_TIMEOUT=8`, `CHAT_INFERENCE_BUDGET=16`, đã cài `compose_reply`; AI readiness HTTP 200. Web và JS bundle HTTP 200; bundle có thông báo mới, không còn chuỗi “Mô hình đang bận”.
- Ba probe model trước rebuild đều thành công (1,63–2,11 giây). Đây là mẫu nhỏ, không phải đo tải và không loại trừ lỗi gián đoạn của nhà cung cấp.

## Chọn suất theo giờ trong chat

Ảnh tiếp theo cho thấy “tôi muốn xem suất 10 giờ” bị trả lại cả lịch. Nguyên nhân: backend chỉ phân giải giờ trong nhánh hỏi giá/ghế, trong khi UI chỉ nhận lệnh chọn theo thứ tự; câu chọn giờ bị gửi tới planner và phân loại thành tra lịch.

Đã mở rộng lệnh chọn suất ở UI, dùng đúng danh sách nguồn/thẻ gần nhất để đối chiếu giờ rồi mở `ChatBooking` có sẵn. Không gọi lại model cho một lựa chọn đã xác định; không giữ ghế hay tạo đơn tự động. Câu hỏi giá/ghế và yêu cầu đổi ngày không bị chặn. Nếu trùng giờ hoặc danh sách đã đổi/rỗng, yêu cầu khách chọn rõ; giữ chặn đổi suất khi đang có bước đặt vé mở.

Kiểm chứng: 39 unit tests web qua; lint và build qua. Năm kịch bản trình duyệt với API fixtures riêng qua (`tests/chat-clock-flow.mjs`): lịch chiếu, thẻ gợi ý, giờ trùng, danh sách cũ, câu hỏi giá. Xác nhận lựa chọn 10:00 mở đúng suất, không gọi planner thêm và không gửi yêu cầu giữ ghế/tạo đơn. Đã rebuild/recreate riêng web, dùng bản mới để chạy kiểm thử trình duyệt.

## Sơ đồ ghế dùng chung với trang đặt vé

Tách renderer `components/ui/SeatMap.jsx` từ trang chọn ghế để cả trang và `ChatBooking` dùng chung hàng/số ghế, màn hình, hình dạng ghế, màu thường/VIP/đôi và chú thích trạng thái. Chat không còn auto-fill làm trộn hàng hoặc khung cuộn dọc 175px. Hàng dài cuộn ngang trong vùng có nhãn và hỗ trợ focus; nút ghế giữ kích thước 44×44px. Nhãn loại ghế dùng chung `formatSeatType`.

Chỉ tách hiển thị: trang chính vẫn giữ ghế ngay khi bấm, chat vẫn chọn trước và nhấn “Giữ ghế”, tối đa 20 ghế. Callback/API giữ, hủy và tạo đơn giữ nguyên.

Kiểm chứng lần này:

- 39 unit tests, ESLint, Vite build và Docker build web qua.
- `chat-seat-map-flow.mjs`: cả trang và chat ở 375px/1280px qua; đối chiếu thứ tự/kích thước, tiền tố A/AA, hàng dài 10 ghế không xuống dòng, cuộn ngang trên điện thoại, trạng thái bị khóa, màu chọn/hover và đúng endpoint giữ ghế. Ảnh kiểm tra lưu ở `tmp/seat-map-*.png` (gitignored).
- Năm kịch bản chọn suất theo giờ tiếp tục qua.
- 14 kịch bản còn lại của `chat-booking-flow.mjs` qua với fixture API: giữ ghế thủ công/gõ lệnh, lỗi/trả kết quả muộn, hủy/đổi ghế, hết hạn, thực đơn, tạo đơn và vé đã phát hành.
- Kịch bản đầu `{typed: true, food: true, retry: true}` của bộ đầy đủ vẫn lỗi khi tìm nút “Thử lại tạo đơn” sau reload. Đã tái hiện trên bản container cũ trước thay đổi sơ đồ. `AIAssistant.updateBooking()` hiện chưa lưu `holdExpiredAt` vào draft, trong khi khôi phục attempt cần mốc đó; không sửa luồng tạo đơn ngoài phạm vi thay đổi giao diện này. Không thử thanh toán thật.

Đã rebuild/recreate riêng web theo cấu hình compose hiện tại. Backend và database không thay đổi trong lượt sửa sơ đồ.
