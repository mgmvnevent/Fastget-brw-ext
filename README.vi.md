# YT-DLP + IDM Bridge v2.5.0 (Portable — Windows / macOS / Linux)

> **[English README](./README.md)** · **Bản Tiếng Việt**

Chrome / Edge / Brave / Arc / Vivaldi / Opera / Chromium Extension (Manifest V3) kết hợp tải đa luồng (`yt-dlp` + `aria2c` + `ffmpeg`), trình phát video All-in-One, engine dựng phim phần cứng, phụ đề AI ngoại tuyến và tích hợp IDM tự động trên Windows.

## Tính năng nổi bật (v2.5.0)
- **Engine dựng phim & Media chuyên nghiệp:**
  - Tăng tốc mã hóa **GPU Hardware H.264** (`VideoToolbox` / `NVENC` / `QSV` / `AMF` / `VAAPI`, tự động fallback `libx264` mượt mà), đầu ra chuẩn QuickTime / Premiere / After Effects (`avc1` + `AAC` + `+faststart`).
  - **Khóa Constant Frame Rate (CFR)** chống lệch tiếng VFR trên After Effects / Premiere Pro.
  - Xuất **Audio WAV 48kHz PCM** không nén cho dựng phim, tạo **Animated GIF 2-pass palette** sắc nét, và tải **Cover PNG** độ phân giải cao nhất.
  - Tự nhận diện luồng chỉ âm thanh chuyển về `.mp3`/`.m4a`, nhúng ảnh bìa & metadata, tách Chapters, quét & tải Playlist theo yêu cầu (`Shift+Click`, tự đánh số `01 - ...` hoặc ghép nối).
- **Chép tệp (`Copy File`) trực tiếp lên Clipboard hệ điều hành:** hỗ trợ macOS / Windows / Linux để `Cmd+V` / `Ctrl+V` thẳng file vừa tải vào Premiere Pro, After Effects, Finder, File Explorer, Telegram, Slack...
- **Trình phát Video All-in-One & Multi-Clip Highlight:**
  - **Volume Booster (100%–400%)** & **Voice Clarity EQ** an toàn CORS (tự phục hồi khi stream chéo miền).
  - **Multi-Clip Highlight**: chọn nhiều đoạn A–B trên cùng một video, ghép thành **1 video Highlight** duy nhất hoặc xuất **từng clip rời**.
  - Điều chỉnh tốc độ vượt 2x (`S`/`D`/`R`/`G`), nhớ tốc độ theo từng tên miền, **Hold-to-Speed** (giữ `H` tua 2x), tua từng frame (`-1f` / `+1f`), lặp A–B, chụp ảnh khung hình gốc, xoay 90° / lật gương và Picture-in-Picture (PiP).
- **Quản lý tải thông minh & Tự động hóa (`Manager` & `Side Panel`):**
  - Mở nhanh dưới dạng **Chrome Side Panel** ngay cạnh video, hỗ trợ phím tắt toàn cục (`Alt+Shift+D` tải video, `Alt+Shift+M` tải MP3, `Alt+Shift+Y` mở Side Panel).
  - **Chống tải trùng lặp** (tùy chọn *Mở file* có sẵn hoặc *Vẫn tải*), **Chia thư mục thông minh** theo trang & quy tắc tên miền tùy chỉnh.
  - Hậu kỳ âm thanh tự động: **Chuẩn hóa âm lượng -14 LUFS** & **Cắt khoảng lặng đầu/cuối**.
  - **Dừng & Lưu Live** an toàn (đóng gói moov atom chuẩn, không hỏng file MP4).
  - Hàng đợi đa luồng (1–5), dán nhiều link tự mở Batch, sao lưu/khôi phục cấu hình JSON v2, giao diện Tiếng Việt & Tiếng Anh (Sáng / Tối) chuẩn WCAG AA.
- **Phụ đề AI ngoại tuyến (`.srt`) bằng Local Whisper:**
  - Chạy hoàn toàn cục bộ trên máy (`mlx-whisper` tối ưu Apple Silicon / `faster-whisper` / `openai-whisper` / `whisper.cpp`), tự khớp timestamp theo tốc độ tua, có gợi ý lệnh cài đặt 1-click khi chưa cài Whisper.

---

## Yêu cầu công cụ
- **Bắt buộc:** Python 3.9+, `yt-dlp`, `ffmpeg` / `ffprobe`
- **Khuyến nghị:** `aria2c` (tải đa luồng nhanh hơn), `deno` hoặc `node` (giải mã JS YouTube nhanh hơn)
- **Tùy chọn — Phụ đề AI ngoại tuyến (Local Whisper):**
  - **macOS (Apple Silicon):**
    ```bash
    uv tool install --python 3.12 mlx-whisper
    ```
  - **Windows / Linux (hoặc macOS Intel):**
    ```bash
    uv tool install --python 3.12 faster-whisper
    ```
- **Windows:** tự động hiển thị & kết nối **IDM (`IDMan.exe`)** nếu đã cài (tự ẩn gọn trên macOS / Linux).

---

## Cài đặt nhanh theo hệ điều hành

Giải nén gói này vào một thư mục cố định trên máy (không xóa sau khi nạp Extension):

### 1. Windows
1. Mở PowerShell trong thư mục vừa giải nén và chạy:
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\install_host.ps1
   ```
   *(Gỡ đăng ký: `powershell -ExecutionPolicy Bypass -File .\uninstall_host.ps1`)*
2. Mở `chrome://extensions` (hoặc `edge://extensions`) → bật **Developer mode** → bấm **Load unpacked** → chọn thư mục `extension/`.

### 2. macOS
1. Cài công cụ qua Homebrew (nếu chưa có):
   ```bash
   brew install yt-dlp ffmpeg aria2 node
   ```
2. Trong Terminal tại thư mục giải nén, chạy:
   ```bash
   chmod +x ./install_host.sh ./uninstall_host.sh ./host/ytdlp_host.sh ./host/ytdlp_host.py
   ./install_host.sh
   ```
   *(Gỡ đăng ký: `./uninstall_host.sh`)*
3. Mở `chrome://extensions` → bật **Developer mode** → **Load unpacked** → chọn thư mục `extension/`.

### 3. Linux (Ubuntu / Debian / Fedora / Arch...)
1. Cài công cụ *(khuyến nghị `yt-dlp` bản mới nhất qua `pipx` / `pip3` hoặc GitHub release nếu distro apt quá cũ)*:
   ```bash
   sudo apt install -y python3 ffmpeg aria2 nodejs zenity
   pip3 install -U yt-dlp
   ```
2. Trong Terminal tại thư mục giải nén, chạy:
   ```bash
   chmod +x ./install_host.sh ./uninstall_host.sh ./host/ytdlp_host.sh ./host/ytdlp_host.py
   ./install_host.sh
   ```
   *(Gỡ đăng ký: `./uninstall_host.sh`)*
3. Mở `chrome://extensions` → bật **Developer mode** → **Load unpacked** → chọn thư mục `extension/`.

Extension ID cố định: `bokhbbhiiojnhnmpemjccnbjmhibocjk`.
