# 📜 Nhật Ký Cập Nhật Phiên Bản (EncoMie Release Notes)

## 🚀 Phiên bản 1.9.4 (Version 1.9.4 - Chống Đứng Hình Từ Giây Đầu, Tối Ưu Server D1 & Tự Động Báo Cáo Lỗi Client)
*Ngày cập nhật: 17/12/2026*

---

### 🛡️ 1. Chống đứng hình từ giây đầu & chống lệch thời lượng video khi dùng file nền `.ts` remux
- **Chuẩn hóa `PTS-STARTPTS` & `+genpts` cho video nền `[0:v]`:** Sửa biểu thức `setpts` từ `PTS/speed` sang `(PTS-STARTPTS)/speed` (và luôn reset `PTS-STARTPTS` cả khi tốc độ `100%`), thêm `-fflags +genpts` trước `-i bg_video`, giới hạn cứng thời lượng xuất theo âm thanh (`-shortest` + `-t`) và chừa lề an toàn `3s` cuối file nền cho chế độ *Chunked Parallel*.

### 📡 2. Tự động báo cáo lỗi ẩn danh, Log render xoay vòng & Hậu kiểm file xuất
- **Hậu kiểm nhanh sau khi xuất (`post_check_exported_video`):** Tự động kiểm tra bằng `ffprobe` ngay sau khi hoàn thành file xuất để cảnh báo tức thì nếu phát hiện lệch thời lượng video/audio `> 5s` hoặc bitrate video `720p+` thấp bất thường (`< 100 kbps` trên clip `≥ 30s` — dấu hiệu đứng hình).
- **Gửi báo cáo lỗi ẩn danh không chặn luồng (`core/error_reporter.py`):** Tự động bắt lỗi crash Python chưa xử lý (`sys.excepthook` / `threading.excepthook`), lỗi render FFmpeg và rollback của Auto-Updater; ẩn hoàn toàn tên thư mục người dùng, email, license key và token trước khi gửi; gộp trùng theo `fingerprint` (10 phút/lần, tối đa 20 báo cáo/ngày) và hỗ trợ tắt qua `telemetry_enabled: false` hoặc `ENCOMIE_DISABLE_TELEMETRY=1`.
- **Log render xoay vòng cục bộ:** Lưu lỗi/cảnh báo tại `%LOCALAPPDATA%\EncoMie\logs\render.log` (`2 MB × 3` bản sao lưu).

### 🖥️ 3. Tối ưu Cloudflare Server, D1 & Giao diện Admin Dashboard mới
- **Tối ưu D1 `audit_log`:** Bổ sung 2 index (`idx_audit_log_created_at`, `idx_audit_log_license_created`), dọn `18,321` dòng `VERIFY_SUCCESS` > 30 ngày (giảm `5.98 MB → 1.67 MB`) và tự động dọn định kỳ trong Cron `scheduled()`.
- **Cơ chế Bảo trì 3 mức (Edge Maintenance Mode On/Off):** Điều khiển qua KV (`off | notice | soft | hard`, 0 lượt đọc D1), luôn bypass cho Admin/Health; App Desktop tự hiển thị **Banner bảo trì** kèm lời nhắn & ETA trên `MainWindow`, hiển thị rõ thông báo bảo trì khi kích hoạt key bị chặn `503` và tự giữ Pro qua Offline Grace Token `48h`.
- **Giao diện Admin Dashboard 4 Tab (Broadcast Carbon):** Tích hợp tab **Báo cáo lỗi Client** (gom nhóm theo `fingerprint`, Trace Drawer), tab **An ninh & Hệ thống** (thanh tiến trình hạn mức D1/Worker/KV + công tắc Bảo trì), giữ nguyên Drawer chi tiết License, vá lỗ hổng XSS trong drawer và loại bỏ gọi đúp API.

### 🔧 Bản vá 1.9.4a (18/12/2026)
- **Sửa lỗi báo sai `'RenderConfig' object has no attribute 'video_only'` cuối quá trình render:** Bỏ điều kiện kiểm tra thuộc tính không tồn tại ngoài khối `try/except` tại bước hậu kiểm file xuất (`core/video_processor.py`).
- **Đồng bộ trạng thái Bảo trì tức thì trên máy đang mở (Smart Polling + `ETag 304` + RAM Cache 15s):** Tự động cập nhật theo chu kỳ thích ứng (`60s` khi đang mở thao tác, `3 phút` khi ẩn, hỏi lại ngay khi quay lại cửa sổ app), tự hiện/ẩn banner khi trạng thái thay đổi; riêng chế độ **`HARD`** khóa nút **Xuất video** mới và cho phép video đang render dở hoàn tất sạch sẽ rồi mới dừng hàng chờ (`drain_for_maintenance`).
- **Tối ưu giao diện Banner bảo trì & sửa lỗi kẹt màu thanh Menu khi đổi Sáng ↔ Tối:** Đồng bộ bảng màu Banner theo Light/Dark Theme, chặn Rich-Text injection (`PlainText`) và giữ nguyên QSS chuẩn của `QMenuBar` (`themePreserveQss`) khi chuyển từ Sáng sang Tối.
- **Hoàn thiện Admin Dashboard:** Bổ sung CRUD đầy đủ cho phần **Ghi chú / User** của License (`PATCH /api/admin/keys/:id/note`), sửa khoảng cách header, đồng bộ giải mã `manifest_token` kênh `stable`/`beta`, dung lượng D1 thực tế và khắc phục lỗi co cắt form trong License Detail Drawer.

---

## 🚀 Phiên bản 1.9.3 (Version 1.9.3 - Đồng Bộ 1:1 Phụ Đề Hộp Bo Góc, Mở Giới Hạn Kéo Layer & 7 Preset Phụ Đề Mẫu Mới)
*Ngày cập nhật: 16/12/2026*

---

### 🎯 1. Đồng bộ 1:1 vị trí chữ phụ đề hộp bo góc giữa Preview và Export (Edit Sub)
- **Căn tâm dòng (`\an4`/`\an5`/`\an6`) + tự động bù đường baseline `OS/2` theo từng file font:** Xử lý triệt để tình trạng chữ phụ đề bị tụt xuống dưới (lệch đệm dọc) và lệch về bên trái khi xuất video ở chế độ hộp nền bo góc trên các font có `winAscent` cao (đặc biệt là `Anton` / `Font Reddit 1`, `Bangers`, `Oswald`...).
- **Khớp `≤ 1 px` trên mọi font chữ:** Tự động đọc thông số `OS/2` (`usWinAscent`, `usWinDescent`, `unitsPerEm`) của từng file `.ttf`/`.otf`/`.ttc`, áp dụng đồng nhất cho toàn bộ 6 font Reddit tích hợp, mọi font hệ thống Windows, font tự import và cả 2 chế độ phụ đề thường lẫn Word-by-Word.

### 🖼️ 2. Mở giới hạn kéo khuất mọi Layer ra ngoài khung hình 16:9
- **Bỏ chặn mép cho 4 vị trí neo góc (`Trên-Trái`, `Trên-Phải`, `Dưới-Trái`, `Dưới-Phải`):** Mở rộng dải lề (`margin_t/b/l/r`) từ `0..4000` sang **`-4000..4000`** đồng bộ với vị trí `Chính giữa` trên cả giao diện **Edit Sub**, **Scale Video**, ô nhập thông số và biểu thức `overlay` của FFmpeg.
- **Tương thích ngược 100%:** Giữ nguyên hoàn toàn hành vi với các dự án `.emie` cũ có giá trị lề `≥ 0`.

### 🎨 3. Bổ sung 7 Preset phụ đề mẫu cho Edit Sub (tận dụng bộ font Reddit tích hợp)
- **6 Preset tiêu chuẩn (dùng được cho cả Free & Pro):** `Reddit Story — Box Bo Goc (Anton)`, `YouTube Documentary — Vang Dien Anh` (`Montserrat Black`), `Netflix Clean — Trang Bong Do` (`Poppins Black`), `Kinh Di / Bi An — Box Xam Khoi` (`Oswald`), `Shorts / Reels — Chu Lon Giua` (`Bebas Neue`) và `Comic / Meme — Bangers Vang` (`Bangers`).
- **1 Preset Word-by-Word mới (Pro):** `Highlight Box Cyan (Pro)` kết hợp hộp nền bo góc `Anton` căn tâm 1:1 với highlight màu xanh Cyan nổi bật.
- **Tự động cập nhật cho người dùng nâng cấp:** Tự động nạp thêm các preset mẫu mới vào danh sách khi lên `v1.9.3` mà không ghi đè preset tự tạo và không tự thêm lại preset người dùng đã xóa.

### 🎙️ 4. Cải thiện độ chính xác đồng bộ sóng âm (Word-by-Word) khi có nhạc nền / tiếng mưa
- **Ngưỡng cắt sóng âm cục bộ theo từng câu (`local_peak_db`):** Tự động tách giọng đọc khỏi nhạc nền kinh dị, tiếng mưa, tiếng sấm ở cuối câu khi file `.srt` kéo dài thời gian sang câu sau — loại bỏ lỗi lệch 4–6 giây ở các đoạn chuyển truyện và giảm mạnh độ trễ ở đoạn giọng đọc nhanh (0 MB cài thêm, giữ nguyên tốc độ xử lý).

---

## 🚀 Phiên bản 1.9.2 (Version 1.9.2 - Nâng Cấp Xóa Nền Xanh Chuẩn Sạch & Giữ Nguyên Tốc Độ Render Khi Ẩn App)
*Ngày cập nhật: 14/12/2026*

---

### 🟩 1. Nâng cấp chất lượng xóa nền xanh (Chroma Key) mịn & sạch viền
- **Khử nền ở độ phân giải gốc trước khi thu nhỏ (`Key → Despill → Scale`):** Đảo thứ tự xử lý để loại bỏ hoàn toàn viền xanh răng cưa/ám cạnh do pha màu khi thu nhỏ layer độ phân giải cao (vòng lặp ngắn vẫn tận dụng FFV1 Alpha-Loop Cache nên không làm chậm render).
- **Tự động dùng `chromakey` (YUV) cho phông xanh lá / xanh dương:** Xóa sạch phông xanh có ánh sáng không đều hoặc đổ bóng mà không ăn lẹm vào màu trắng/xám/chủ thể; tự động giữ `colorkey` (RGB) khi xóa nền đen/trắng/trung tính (như hiệu ứng tuyết rơi).
- **Sửa lỗi khử ám màu (`Despill`) & đồng bộ 1:1 giữa Preview và Export:**
  - Hiệu chuẩn đúng công thức cường độ `despill` của FFmpeg (`mix=0.5`, `green/blue=-spill`) khớp 1:1 với bản xem trước và đặt mặc định `Tràn màu = 0.50` cho layer mới (giữ nguyên giá trị cũ trên các file `.emie` đã lưu).
  - Sửa lỗi tự chạy nhầm `despill=type=green` khi xóa nền đen (`#000000`) hoặc màu trung tính.

### ⚡ 2. Giữ nguyên tốc độ Render khi ẩn ứng dụng xuống Taskbar (Chế độ thường)
- **Tắt bóp xung EcoQoS cho chế độ `turbo` (1 luồng) và `balanced` (2 luồng):** Khi không bật Ultra Turbo và thu nhỏ EncoMie xuống taskbar, Windows 11 sẽ không còn tự hạ xung / đẩy `ffmpeg.exe` xuống E-core làm chậm render, trong khi vẫn giữ giới hạn 50%–65% CPU và mức ưu tiên `BELOW_NORMAL` để máy chạy mượt khi làm việc khác.

---

## 🚀 Phiên bản 1.9.1 (Version 1.9.1 - Mặt Nạ Độ Mờ Opacity Mask Chuẩn Premiere Pro)
*Ngày cập nhật: 12/12/2026*

---

### 🎭 1. Mặt nạ độ mờ (Opacity Mask — Ellipse & 4-Point Rectangle)
- **Tách riêng mục `Độ mờ (Opacity)` chuẩn Premiere Pro:** Tách `Opacity` (`0–100%`) ra khỏi nhóm Biến đổi thành mục điều khiển độc lập với thanh công cụ tạo nhanh **◯ Ellipse** và **▭ 4-Point**, đồng bộ đầy đủ các thông số quen thuộc: **Mask Feather** (`0–500 px`), **Mask Opacity** (`0–100%`), **Mask Expansion** (`-200..+200 px`) và **Inverted** (đảo ngược khoét lỗ).
- **Kéo thả trực tiếp trên Live Preview (1:1 WYSIWYG):** Hỗ trợ bật **Mask Path (Chỉnh Preview)** để kéo di chuyển tâm và co giãn 8 nút ngay trên cả 2 chế độ **Edit Sub** và **Scale Video**; tự động lưu/nạp vào `.emie` và giữ nguyên tốc độ render (< 0.5% CPU nhờ ghép mask PNG tĩnh qua `alphamerge` kết hợp mượt với `opacity`, `crop`, `chroma_key`, `luma_key`).

### ⚡ 2. Tối ưu trải nghiệm Render Batch
- **Gỡ bỏ bước tạo cache nền trước khi render (`Shared-BG Proxy Cache`):** Bắt đầu render ngay video đầu tiên mà không tốn nhiều GB ổ đĩa tạm hay chờ dựng nền trước, tận dụng trực tiếp đường ống **Vulkan GPU (`libplacebo` + `gblur_vulkan`)** và **Alpha-Loop Cache** siêu nhẹ.

---

## 🚀 Phiên bản 1.9.0 (Version 1.9.0 - Kiến Trúc Render Hybrid GPU Vulkan & Tự Động Hóa Phần Cứng)
*Ngày cập nhật: 10/12/2026*

---

### ⚡ 1. Kiến trúc Render Hybrid 4 Giai Đoạn (Vượt tốc độ Media Encoder, giữ RAM nhẹ)
- **Tăng tốc GPU Vulkan (`libplacebo` + `gblur_vulkan`):** Nâng cấp lõi xử lý lên **FFmpeg 9.1 Full**, tự động đẩy các tác vụ nặng nhất (`scale` 2K/4K, 3D LUT `.cube` chuẩn màu `lut_type=normalized`, làm mờ nền `gblur_vulkan`) lên GPU Vulkan và tự động lùi mượt về CPU trên máy không hỗ trợ.
- **Render chia đoạn song song (`Chunked Parallel`):** Tự động chia video dài thành tối đa **3 đoạn song song** khi chạy 1 luồng / Ultra Turbo, tự cắt và đồng bộ phụ đề `.srt`/`.ass` chuẩn xác rồi ghép lossless + mux âm thanh 1 lần (tăng tốc **~2.6×** cho video có phụ đề `libass`).
- **Cache Alpha-Loop & Gộp lớp tĩnh cấp Batch:** Tự động gộp các lớp ảnh PNG tĩnh liên tiếp thành 1 lớp và pre-bake 1 vòng lặp duy nhất (`ffv1 yuva420p`) cho các clip hiệu ứng ngắn (`≤ 45s`, kể cả hiệu ứng nền xanh chroma-key / luma-key / opacity 4K/1080p), tái sử dụng cho cả batch (tăng tốc **>3.5×** trên lớp hiệu ứng 4K).
- **Cache nền dùng chung cấp Batch (`Shared-BG Proxy Cache`):** Tự động sơ chế nền nặng dùng chung (2K/4K, chỉnh màu LUT, làm mờ, zoom) 1 lần duy nhất cho cả batch trong khi vẫn giữ nguyên 100% logic chọn ngẫu nhiên thời điểm `bg_start` và làm chậm; tự động xóa sạch khi hoàn tất hoặc khi bấm Hủy render.
- **Tối ưu bộ mã hóa GPU & I/O:** Hiệu chuẩn chất lượng nén NVENC (`-rc vbr -cq 26` H.264/HEVC, `-cq 30` AV1), stream-copy trực tiếp âm thanh `.m4a` AAC, ghi file xuất nguyên tử chống hỏng file và tự dọn thư mục tạm sau sự cố.

### 🖥️ 2. Tự động quét phần cứng lọc Codec & Hướng dẫn tiếng Việt
- **Hỗ trợ đa nền tảng GPU:** Bổ sung **AV1 NVENC (RTX 40/50)**, **Intel Quick Sync (QSV)** và **AMD Radeon (AMF)** bên cạnh NVIDIA NVENC và CPU (`libx264`/`libx265`).
- **Tự lọc Codec tương thích:** Tự động nhận diện hãng GPU trên máy và kiểm tra nhanh codec chạy được ngay trên luồng nền (không làm chậm khởi động), tự ẩn các codec không hỗ trợ để tránh bấm nhầm gây lỗi.
- **Tooltip tiếng Việt thân thiện:** Rê chuột vào từng tùy chọn trong mục **Codec xuất** sẽ hiển thị giải thích rõ ràng về tốc độ, độ nhẹ file và độ tương thích YouTube/TikTok/CapCut/Premiere.

### 🛡️ 3. Tự kiểm tra tương thích & Nâng cấp FFmpeg an toàn trong ứng dụng
- **Menu *Help → Kiểm Tra FFmpeg & GPU...*:** Hiển thị rõ đường dẫn `ffmpeg.exe` đang dùng, phiên bản, tình trạng hỗ trợ GPU Vulkan và đề xuất nâng cấp khi máy có GPU rời nhưng đang dùng bản FFmpeg rút gọn.
- **Cài đặt bảo mật ký Ed25519 + SHA-256:** Hỗ trợ tải gói `ffmpeg_package` tách riêng từ manifest đã ký, lưu tại `%LOCALAPPDATA%\EncoMie\bin` kèm biên lai xác thực `ffmpeg_receipt.json` (chống giả mạo binary, không cần quyền Admin, không bị mất khi auto-update app) và áp dụng ngay lập tức không cần khởi động lại.

---

## 🚀 Phiên bản 1.8.5 (Version 1.8.5 - Ultra Turbo Mode & Giao Diện Sáng / Tối)
*Ngày cập nhật: 08/12/2026*

---

### ⚡ 1. Chế độ Render Tốc Độ Tối Đa (Ultra Turbo Mode)
- **Giải phóng toàn bộ sức mạnh CPU:** Đặt mức ưu tiên tiến trình FFmpeg lên `ABOVE_NORMAL_PRIORITY_CLASS`, mở khóa 100% luồng CPU (cả P-core lẫn E-core), tắt chế độ tiết kiệm năng lượng EcoQoS trên Windows 11 và giữ máy không ngủ khi đang render (`SystemAwakeGuard`).
- **Khóa độc quyền 1 luồng toàn máy (`UltraTurboLease`):** Đảm bảo tại mọi thời điểm chỉ có duy nhất **1 tiến trình FFmpeg** chạy ở chế độ Ultra Turbo, tự động khóa số luồng đồng thời về `1` khi bật để tránh tranh chấp tài nguyên và quá nhiệt.
- **Popup cảnh báo xác nhận & mở rộng quyền dùng:** Hiển thị cảnh báo rõ về nhiệt độ/tải hệ thống trước khi bật và mở khả dụng cho cả gói **Free** lẫn **Pro**.

### ☀️ 2. Chuyển đổi Giao diện Sáng / Tối (Dark & Light UI)
- **Bảng màu Studio Daylight cân chỉnh tương phản:** Hỗ trợ chuyển đổi tức thì giữa **Dark UI (Broadcast Carbon)** và **Light UI (Studio Daylight)** qua nút nhanh ở góc phải thanh menu hoặc **View → Chuyển Giao Diện Sáng / Tối** (`Ctrl+Shift+T`), tự động lưu lựa chọn vào `settings.json` và đồng bộ thanh tiêu đề Windows 10/11.
- **Hiệu ứng chuyển cảnh Cross-Fade mượt mà (180ms):** Khóa repaint nguyên tử kết hợp lớp phủ mờ dần `OutCubic` và tối ưu cập nhật nền theo lô cho các tab ẩn, giảm thời gian chuyển đổi từ ~2,4 giây xuống ~0,2 giây.
- **Bảo toàn độ chính xác màu Video & Phụ đề:** Giữ nguyên nền tối cho khung `LiveFramePreview`, `VideoLayoutPreview`, `SubtitlePreviewWidget`, biểu đồ `CurveEditor` và các ô màu mẫu ở chế độ Sáng.

### 🛠️ 3. Tinh chỉnh Giao diện & Trải nghiệm
- Chuyển cụm thông số tốc độ nền `Chậm min / Chậm max` từ tab **Xuất** về đúng mục **Lớp → Nền**.
- Sửa hộp thoại `ColorPickerPopup` tự động kẹp vào vùng màn hình khả dụng (bật lên phía trên khi mở gần taskbar) và mở rộng nút `ColorPickerButton` để không bị cắt ký tự cuối mã HEX.
- Sửa mũi tên dropdown `Phông chữ` và đồng bộ `QPalette` giúp tab **Xuất** luôn hiển thị đúng nền tối ở Dark UI.

---

## Patch 1.8.3 
*Ngày cập nhật: 8/12/2026

--1.Bổ sung thêm khả di di chuyển đa hướng thay vì trên dưới như hiện tại.
--2. sửa lại giao diện cho đồng nhất của 1 chức năng. 

## 🚀 Phiên bản 1.8.2 (Version 1.8.2 - Kéo Thả Phụ Đề Trực Tiếp Trên Preview)
*Ngày cập nhật: 08/12/2026*

---

### 🖱️ 1. Di chuyển dòng phụ đề trực tiếp trên khung Preview
- **Kéo–thả trực quan 1:1:** Giờ có thể rê chuột vào dòng phụ đề ngay trên khung **Live Preview** (con trỏ bàn tay + khung hướng dẫn đứt nét) và kéo trực tiếp lên/xuống (và trái/phải với phụ đề căn lề trái/phải) thay vì phải gõ tay số pixel trong ô Lề dọc / Lề trái / Lề phải.
- **Tự đồng bộ 2 chiều:** Mọi thao tác kéo thả đều hiển thị nhãn tọa độ tức thì (`Lề dọc: XXpx`), tự cập nhật ngược lại các ô thông số `Lề dọc` / `Lề trái` / `Lề phải` + lưới vị trí 3×3 và khớp 1:1 với bản xuất FFmpeg/ASS.
- **Chuyển mượt từ vị trí Giữa (Middle):** Kéo phụ đề đang ở hàng giữa lên/xuống sẽ tự chuyển neo sang Trên/Dưới mà không bị giật vị trí.

---

## 🚀 Phiên bản 1.8.1 (Version 1.8.1 - Auto-Update, Word-by-Word Subtitles & Lumetri Color)
*Ngày cập nhật: 08/12/2026*

---

### 🔄 1. Hệ thống Tự động Cập nhật Bảo mật (Auto-Update)
- **Kiến trúc xác thực đa lớp (Fail-Closed):** Tách riêng khóa ký phát hành **Ed25519 giữ offline** (`scripts/sign_release.py`, `_UPDATE_PUBLIC_KEY_B64` trong `core/security.py`), độc lập hoàn toàn với khóa License. Xác thực chữ ký manifest, chống hạ cấp phiên bản (`new > current`), chống cross-channel replay, giới hạn HTTPS + allowlist tên miền ở mọi bước redirect, kiểm tra `SHA-256` & giới hạn dung lượng khi tải, giải nén chống Zip-Slip/symlink/ADS.
- **Trình cập nhật nguyên tử & tự động Rollback (`EncomieUpdater.exe`):** Tách thành helper stdlib riêng biệt (`updater_entry.py`), chờ ứng dụng thoát hẳn, xác thực lại `exe_sha256` trước và sau khi thay file, bảo toàn tuyệt đối `bin/` (FFmpeg), `presets/`, `settings.json` và `%APPDATA%\EncoMie`, tự động khôi phục từ `_update_backup/` nếu có lỗi I/O và hạ quyền (de-elevate) khi khởi động lại sau UAC.
- **Tối ưu dung lượng tải & Hạ tầng server:** `build_nuitka.py` xuất tách 2 gói `_Update.zip` *(không kèm `bin/` ~193 MB)* và `_Full.zip`; Cloudflare Worker bổ sung `GET /api/update/latest` (đọc từ KV, **0 lượt đọc D1**) và `PUT /api/admin/update-manifest`.
- **Giao diện thân thiện:** Thêm mục **Help → Kiểm Tra Cập Nhật...**, badge `Cập nhật vX.Y.Z` trên thanh menu, hộp thoại `UpdateDialog` hiển thị changelog tiếng Việt, tự động khóa nút cập nhật khi đang render và thực thi chặt các bản vá `mandatory`.

### 🗣️ 2. Phụ đề Word-by-Word (Highlight & Hiện dần từng từ)
- **2 chế độ mới dựa trên phân tích sóng giọng đọc (`core/word_aligner.py`):**
  - **Highlight từng từ trên cả câu:** Giữ nguyên cụm câu, tự động đổi trực tiếp màu chữ của từ đang đọc (không dùng hộp nền từng từ), hỗ trợ làm mờ từ chưa đọc tới và gom cụm thông minh theo dấu câu / khoảng lặng.
  - **Hiện dần từng từ:** Các từ xuất hiện nối tiếp theo giọng đọc, tùy chọn tô nổi từ mới nhất và cố định vị trí dòng tránh giật ngang.
- **5 Preset mẫu thiết kế sẵn:** `Highlight Hormozi (Pro)`, `Highlight Cam Dim (Pro)`, `Highlight Kinh Di Mint (Pro)`, `Hien Dan Ke Chuyen (Pro)`, `Hien Dan Kinh Di (Pro)` kèm **Nghe thử 60s** thời gian thực khớp 1:1 giữa Preview và bản xuất ASS/FFmpeg.

### 🎨 3. Chỉnh màu Lumetri Color (Lite)
- Bổ sung bảng chỉnh màu chuyên dụng (`ui/color_grade_panel.py`, `core/color_lut.py`, `core/color_preview.py`) hỗ trợ Exposure, Contrast, Highlights, Shadows, Saturation, Temperature, Tint, Curves với độ khớp cao giữa Live Preview và filter FFmpeg.

### 🔐 4. Củng cố Bảo mật, Quota & Ổn định (Wave 3)
- Ghi file cấu hình/cache nguyên tử (`atomic_write_json` + `file_lock`), chống race condition khi reserve/refund render quota, đồng bộ khóa quyền Free/Pro fail-closed và bảo vệ chống tua ngược đồng hồ khi chạy offline.

---

## 🚀 Phiên bản 1.6 (Version 1.6 - License Hardening, Subtitle Fidelity & Performance)
*Ngày cập nhật: 04/09/2026*

---

### 🔐 1. Nâng cấp Hệ thống Bản quyền (License Security)
- **Token ký Ed25519**: Server trả về *license token* ký bằng khóa bất đối xứng; client chỉ giữ **public key** nhúng sẵn. Không còn dùng chung secret HMAC cho response ⇒ **không thể dựng server giả**.
- **Đồng hồ offline = `exp` của token** (UTC tuyệt đối, ~48h). Gỡ bỏ hoàn toàn cơ chế "grace period = `now − saved_at`" và heuristic phát hiện xoay đồng hồ.
- **Request bắt buộc ký**: HMAC-SHA256 + `nonce` dùng một lần + `timestamp` ±120s. Server từ chối mọi request không ký / replay.
- **Ràng buộc thiết bị thật (server)**: bảng `license_devices` enforce `max_devices`, có trần lifetime activation, **fuzzy HWID match** (đổi MAC + hostname vẫn nhận, đổi MachineGuid thì không).
- **`core/entitlements.py` (mới)**: kẹp `RenderConfig` theo `features` trong token *trước mỗi lần render* — không token hợp lệ ⇒ coi như gói `free` (tắt NVENC → `libx264`, giới hạn số layer, bật cờ watermark). Patch `is_valid=True` một mình không mở khóa Pro.
- **Secrets rời khỏi repo**: nạp qua `wrangler secret` (xóa `ADMIN_TOKEN`/`SERVER_SECRET` khỏi `wrangler.toml`).
- Server bản quyền: thêm rate-limit per-key trên Cloudflare KV, cron quét bất thường 30 phút, CORS thắt lại cho `/api/admin/*`.

### 📝 2. Sửa Tỉ lệ & Bóng đổ Phụ đề khi Render (Subtitle Fidelity)
- **Khớp tỉ lệ preview ↔ video xuất**: đường phụ đề không-bo-góc trước đây đưa thẳng `.srt` cho filter `subtitles` của FFmpeg → libass tự tạo ASS với `PlayResY ≈ 288` → chữ/lề **to gấp ~2.5×** so với tab Edit Sub. Nay luôn chuyển sang `.ass` có `PlayResX/Y: 1280/720` qua hàm mới `convert_srt_to_ass_simple`.
- **Sửa "đuôi bóng" của hộp phụ đề**: với nền hộp (`BorderStyle=3`), ASS `Shadow>0` vẽ bóng bằng **màu hộp** lệch xuống-phải → ra một dải đặc vài px. Nay hộp dùng `Shadow=0`; đường không-nền vẽ bóng đúng trên **chữ** với `shadow_color`/`shadow_opacity`.
- **Sửa bug canh lề trên/giữa**: bỏ bảng remap keypad→SSA-legacy (sai trong ngữ cảnh ASS v4+); dùng thẳng mã numpad 1–9.

### 📐 3. Nâng Kích cỡ Layer lên 150%
- Ô "Cỡ (%)" của từng layer: `10–100` → `10–150`. Cập nhật đồng bộ 5 chỗ: spinbox, ngưỡng phần trăm ở 2 preview (Edit Video / Edit Sub), clamp kéo–giãn, và lúc render (`video_processor.py`). Vùng 101–150 giờ luôn là **phần trăm** khung hình.

### ⚡ 4. Tối ưu Hiệu năng & Độ mượt UI
- **Hết đơ định kỳ**: watchdog anti-tamper (`scan_suspicious_processes` ~175ms) và heartbeat bản quyền (request mạng) trước đây chạy **trên UI thread mỗi 3s / 2 phút**. Nay chuyển sang `QThreadPool` nền (`_BgProbeTask`, `_LicenseCheckTask`), chu kỳ 5s.
- **Khởi động nhanh hơn ~1.3s**: bỏ `detect_system_info()` chặn trong `MainWindow.__init__` (**1796ms → ~520ms**). Viết lại `detect_system_info` dùng Win32 ctypes (`GlobalMemoryStatusEx`, `GetSystemTimes`) + registry thay cho 4× `wmic` (**~1150ms → ~30ms**).
- **License check trong batch**: kiểm 1 lần đầu batch + tối đa 1 lần/phút (trước đây mỗi video: ~175ms scan + 1 request mạng).
- **Encoder**: NVENC `-preset p1 → p4` (chất lượng tốt hơn nhiều, tốc độ GPU gần như y hệt). Bỏ hệ số luồng `×1.2` gây over-subscribe; `-filter_threads = (số nhân − 2) // số job song song`; encoder `-threads 0`; bỏ `-threads` trước mỗi input. CPU x264 `fast → veryfast`.
- **Sạch log**: 53 lệnh `print()` chẩn đoán trong đường render → logger `encomie.video` (tắt mặc định, bật bằng `ENCOMIE_DEBUG=1`). Tránh lỗi ghi stdout trong build no-console.

### 📦 5. Đóng gói Bảo mật hơn (`build_nuitka.py` mới)
- Script đóng gói bằng **Nuitka** (`--standalone`, compiler `zig` tự tải) — biên dịch Python → C, **không còn bytecode `.pyc` để giải ngược**. `build.py` (PyInstaller) giữ làm dự phòng.
---

## 🚀 Phiên bản 1.5 (Version 1.5 - Modern Light Theme & UI Enhancement)
*Ngày cập nhật: 28/07/2026*

---

### 🎨 1. Tải Tạo Giao Diện Sáng Hiện Đại (Modern Light Theme UI Redesign)
- **Hệ thống màu sắc mới**: Chuyển sang tone màu sáng hiện đại chuẩn macOS/iOS với màu nền chính `#F8FAFC`, đường viền mịn `#E2E8F0`, màu tương tác xanh iOS `#007AFF` và chữ sắc nét `#0F172A`.
- **Tối ưu hóa mã nguồn QSS**: Gom và nhúng trực tiếp toàn bộ chuỗi định dạng StyleSheet vào hàm `MainWindow._apply_theme()`, loại bỏ file phụ giúp dự án gọn gàng, khởi chạy nhanh nhẹn.

### 🧭 2. Tái Cấu Trúc Thanh Navigation & Panel Trái
- **Căn lề góc trái**: Đưa 2 nút quản lý tiến trình **📂 Mở dự án** và **💾 Lưu dự án** về sát góc trái ngoài cùng.
- **Thống nhất ô chọn thư mục Xuất (Output Folder)**: Loại bỏ ô chọn "Xuất:" dư thừa ở cột trái của chế độ `🎬 Edit Video Scale`. Cả 2 chế độ (Biên tập Phụ đề & Biên tập Video) giờ đây dùng chung 1 thư mục xuất duy nhất trong tab **Cài đặt xuất** (`self.pick_output`), giúp giao diện cực kỳ tối giản.
- **Căn CHÍNH GIỮA cụm chuyển chế độ (Mode Switcher)**:
  - Đưa cụm nút chuyển mode **`📝  Biên tập Phụ đề`** và **`🎬  Edit Video Scale`** vào **chính giữa trung tâm** thanh Header với khoảng giãn cách cân đối 2 bên.
  - Tối ưu nhãn nút bấm và khoảng lề padding (`white-space: nowrap`), loại bỏ 100% tình trạng che khuất hoặc mất chữ.

### 📊 3. Khôi Phục Bảng Dánh Sách Tệp Tật Trung Mật Độ Cao (High-Density Grid Table)
- **Hiển thị 23+ dòng cùng lúc**: Khôi phục bảng dữ liệu lưới `PairTable` gọn gàng (`row height: 26px`), cho phép người dùng quan sát số lượng lớn tệp tin trên một màn hình mà không cần cuộn nhiều.
- **Màu sắc thông tin rõ ràng & Bổ sung trạng thái `⚠️ Lệch file`**:
  - Cột **AUDIO / MEDIA**: Nhãn file hiển thị màu xanh lam tươi `#007AFF`.
  - Cột **PHỤ ĐỀ (.SRT)**: Nhãn file hiển thị màu xanh lam tươi `#007AFF`.
  - Cột **TRẠNG THÁI**: `✓ Khớp` (Xanh ngọc `#10B981`), `⚠️ Lệch file` (Màu cam hổ phách `#D97706` khi số hiệu hoặc tên tệp audio và phụ đề không khớp nhau), `✗ Thiếu file` (Màu đỏ `#EF4444`).
- **Tự động nhận diện lệch số hiệu/tệp**: Hàm `build_pairs()` tự động trích xuất chỉ số (ví dụ: Audio `[226]` vs SRT `228`) để phát hiện và cảnh báo `⚠️ Lệch file` lập tức.
- **Sửa lỗi định dạng chuỗi chỉ số**: Thêm bộ xử lý `try ... except` ép kiểu an toàn khi format chỉ số `pair.index`, khắc phục triệt để lỗi `Unknown format code 'd' for object of type 'str'` khi quét danh sách lớn.

### 📐 4. Tối Ưu Bố Cục Khi Phóng To Màn Hình (Fullscreen Layout Stretch Fix)
- **Bổ sung Bottom Stretch Spacers (`addStretch(1)`)**: Thêm khoảng dồn ở cuối các bảng điều khiển (`VideoLayerConfigWidget`, `SubtitleStyleEditor`, `Tab Export`).
- **Khắc phục khoảng hổng**: Khi phóng to cửa sổ (Maximized / Fullscreen), tất cả các hàng nút bấm & ô nhập liệu vẫn gom khít khao ở phía trên, triệt tiêu hiện tượng các ô bị giãn xa nhau ra.
- **Cuộn dọc bảng Biên tập Phụ đề (`SubtitleStyleEditor`)**: Chuyển các nhóm tùy chỉnh (Font, Stroke, BG, Shadow, Position 3x3 Grid) sang bố cục cột dọc cuộn mượt mượt, tràn 100% chiều rộng cột phải.

---

## 🛠️ Hướng Dẫn Khởi Chạy
```bash
python main.py
```
