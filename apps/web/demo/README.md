# Quay video demo

Script Playwright tự thao tác trên hệ thống thật (Docker Compose) và ghi lại mỗi cảnh thành một clip `.webm` 1920×1080, không có tiếng. Lời thoại để lồng tiếng nằm trong `narration.json`. Nhịp quay tự căn theo lời thoại, nên mỗi câu thoại luôn có đủ thời gian hình.

## Chuẩn bị

1. Chạy stack: `docker compose --env-file .env.microservices -f compose.yml up -d`.
2. Tạo `apps/web/demo/.env.demo` (đã có trong gitignore) với `DEMO_CUSTOMER_USER/PASS`, `DEMO_CUSTOMER2_USER/PASS` và `DEMO_ADMIN_USER/PASS`. Tài khoản admin cần vai trò ADMIN.
3. Kiểm tra: `node demo/preflight.mjs`.

## Quay

```powershell
cd apps/web
npm run demo:record                      # tất cả cảnh
npm run demo:record -- --scene 08        # quay lại một cảnh
npm run demo:record -- --scene 03-06     # các cảnh 03–06 dùng chung trạng thái (suất, ghế, đơn), quay liền nhau
npm run demo:record -- --scene 01 --headed
npm run demo:script                      # tạo narration.md có mốc thời gian thực tế
npm run demo:frames -- ../../tmp/demo-video/clips/06-vnpay.webm 8   # ảnh xem nhanh các khung hình
```

Clip, `timeline.json` và `narration.md` được ghi vào `tmp/demo-video/clips/`. Mỗi clip có mốc `ready`; cắt bỏ phần trước mốc đó khi dựng.

Biến tùy chọn: `DEMO_ZOOM` (mặc định 1.25, phóng chữ cho dễ đọc), `DEMO_SPEECH_RATE` (âm tiết/giây, mặc định 2.8), `DEMO_PACE`, `UI_BASE_URL` (mặc định `http://localhost:5173`, phải trùng origin mà VNPay trả về).

## Lồng tiếng và ghép video (VieNeu-TTS)

Giọng đọc được sinh bằng [VieNeu-TTS](https://github.com/pnnbao97/VieNeu-TTS) (v3 Turbo, chạy CPU/ONNX), mặc định giọng "Hải Đăng". Cài một lần:

```powershell
git clone --depth 1 https://github.com/pnnbao97/VieNeu-TTS.git tmp/vieneu-tts
python -m venv tmp/vieneu-venv
tmp/vieneu-venv/Scripts/python -m pip install -e tmp/vieneu-tts imageio-ffmpeg "tokenizers==0.22.2"
```

`tokenizers` 1.0 làm hỏng VieNeu (lỗi `'Tokenizer' object has no attribute 'encode'`), nên phải ghim bản 0.22.2 theo `uv.lock` của repo đó.

```powershell
tmp/vieneu-venv/Scripts/python apps/web/demo/dub/tts.py                 # sinh giọng các câu mới/đổi -> tmp/demo-video/tts/
tmp/vieneu-venv/Scripts/python apps/web/demo/dub/tts.py --voice "Minh Đức" --force   # đổi giọng
tmp/vieneu-venv/Scripts/python apps/web/demo/dub/build_video.py         # ghép -> tmp/demo-video/*.mp4 + .srt
```

`build_video.py` đặt mỗi câu đúng tại mốc của nó, giữ hình khi câu trước đọc chưa xong và tua nhanh (tối đa 2.5 lần) các đoạn im lặng dài; thêm `--no-speedup` nếu không muốn tua. Kết quả là `Cinema-Booking-demo-khong-tieng.mp4`, `Cinema-Booking-demo-long-tieng.mp4` (cùng hình) và phụ đề `Cinema-Booking-demo.srt`. Cảnh 07: thả file `07-email.mp4` (hoặc .webm/.mov) vào `tmp/demo-video/clips/` rồi chạy lại `build_video.py`.

## Ghi chú

- Cảnh 07 (email xác nhận) quay tay. Notification gửi email thật qua SMTP tới địa chỉ của khách 1.
- Cảnh 04 dùng tài khoản admin làm "khách khác" giữ ghế qua API ngay trước khi khách 2 bấm, để tạo tình huống tranh chấp thật (server trả 409).
- Cảnh 06 dùng thẻ test NCB công khai của VNPay sandbox.
- Trước mỗi lượt, script tự dọn đơn PENDING và các lượt giữ ghế cũ của tài khoản demo.
