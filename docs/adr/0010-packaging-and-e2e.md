# ADR 0010 — Đóng gói và kiểm thử tổng thể (GĐ5)

- Trạng thái: Chấp nhận (GĐ5)

## Bối cảnh

App gồm ba phần chạy cùng nhau:

- lõi Rust và webview của Tauri;
- sidecar Python có thư viện native: PyMuPDF, onnxruntime, OpenCV, pandas;
- WebView2 có sẵn trên Windows 11.

Bản phát hành phải chạy trên máy không cài Python hay uv. Kiểm thử tổng thể phải chạy đúng app thật,
gồm cả IPC Tauri, và phải thoả ba điều kiện:

- không tốn phí gọi model;
- không đụng dữ liệu hay API key thật của người dùng;
- không phải mở hộp thoại native.

## Quyết định

### Sidecar: PyInstaller dạng một thư mục, đi kèm như tài nguyên

`backend-python/packaging/spinx-backend.spec` build ra `dist/spinx-backend/spinx-backend.exe` cùng
thư mục `_internal/`, tổng khoảng 290 MB và 880 file.

Không dùng dạng một file vì hai lý do:

- mỗi lần khởi động phải giải nén khoảng 300 MB vào `%TEMP%`;
- khi app crash, Job Object giết sidecar, và bản giải nén bị bỏ lại.

Bundle chỉ kèm những gì app dùng:

- 3 model OCR: PP-OCRv5 mobile để dò chữ, bộ nhận dạng chữ Latin, bộ phân loại góc.
- Bỏ `opencv_videoio_ffmpeg` (39 MB), vì app chỉ đọc ảnh.
- Bỏ các model ONNX bố cục của `pymupdf/layout` và `mupdf-devel`.

`console=True` giữ stdin/stdout làm ống bootstrap/handshake. Rust tạo tiến trình với
`CREATE_NO_WINDOW` nên không hiện cửa sổ console.

`tauri.release.conf.json` gộp vào cấu hình chính khi build bản phát hành:

- chép `dist/spinx-backend/` vào `sidecar/` trong thư mục tài nguyên;
- bộ cài NSIS cài cho người dùng hiện tại (không cần quyền admin), giao diện tiếng Việt;
- có thêm bộ cài MSI.

Cấu hình chính không chứa phần tài nguyên này, nên `cargo build`/`tauri dev` không cần sidecar đã đóng
gói. Bản release tìm sidecar tại `<resource_dir>/sidecar/spinx-backend.exe` (`launch::packaged_command`).

`scripts/build-release.ps1` chạy trọn quy trình:

1. kiểm tra bốn số phiên bản khớp nhau;
2. PyInstaller;
3. kiểm thử bản exe đóng gói;
4. `tauri build`;
5. in SHA-256 của bộ cài.

### Kiểm thử sidecar đóng gói

Có biến `SPINX_SIDECAR_EXE` thì `tests/test_sidecar_process.py` chạy với bản exe thay cho
`python -m spinx_backend`. Bộ test này kiểm tra handshake, lifeline, shutdown và bootstrap sai.

`tests/test_packaged_sidecar.py` nạp BCTC Q3/2026 của HPG vào bản exe:

- cache OCR được chép sẵn, trừ 3 trang bảng cân đối, nên OCR (onnxruntime + model đi kèm) phải
  chạy thật;
- các đẳng thức kế toán phải đúng;
- ảnh trang PDF phải render được.

### Kiểm thử tổng thể: Playwright nối vào WebView2 qua CDP

`frontend-rust/e2e/` khởi động file `spinxstock.exe` thật với
`WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=--remote-debugging-port=<port>`. Sau đó
`chromium.connectOverCDP` điều khiển chính cửa sổ app. Playwright không tải trình duyệt nào, và không
cần `tauri-driver` hay `msedgedriver` khớp phiên bản.

Để cô lập, app có ba móc kiểm thử, chỉ bật khi đặt biến môi trường tương ứng:

| Biến | Tác dụng |
|---|---|
| `SPINX_DATA_DIR` | thư mục dữ liệu thay cho `%APPDATA%\com.spinxstock.app` |
| `SPINX_CREDENTIAL_STORE=off` | không đọc/ghi Windows Credential Manager; chỉ dùng biến `SPINX_<ACCOUNT>` |
| `SPINX_TEST_PICK_FILES` | lệnh chọn file trả về mảng đường dẫn JSON này thay vì mở hộp thoại |

Harness còn làm thêm mấy việc:

- Profile WebView2 đặt riêng (`WEBVIEW2_USER_DATA_FOLDER`), để chạy được song song với app thật đang
  mở.
- Môi trường con được xoá mọi biến `SPINX_*`, `ANTHROPIC_*`, `WEBVIEW2_*` kế thừa.
- Cache OCR của BCTC mẫu được chép sẵn để nạp tài liệu nhanh.

Agent dùng provider `local` trỏ tới một server Ollama giả (`e2e/stub-llm.ts`):

- lượt 1 gọi công cụ `get_metrics`;
- lượt 2 viết báo cáo 3 phần, chép nguyên văn các giá trị có trích dẫn mà công cụ trả về.

Bước kiểm tra số liệu của app (không phải của stub) quyết định báo cáo đạt hay không. Vì vậy test vẫn
đi qua đủ registry trích dẫn, grounding, lưu báo cáo, giao diện và ngăn nguồn.

Các bước kiểm thử, chạy nối tiếp trên một phiên app:

1. sidecar sẵn sàng;
2. nạp BCTC qua nút chọn file;
3. ô BCTC mở đúng ảnh trang PDF;
4. phân tích AI đạt kiểm tra số liệu;
5. lưu cấu hình vào `settings.toml`;
6. khởi động lại backend thì có tiến trình mới;
7. đóng app bằng WM_CLOSE: mã thoát 0, sidecar tắt theo, không có lỗi console.

### Hồi quy trên BCTC thật

`tests/test_samples.py` chạy trên 9 BCTC thật của FPT, HPG, VCB, TCB, gồm năm 2025 đã kiểm toán và
Q3/2026, chỉ dùng cache OCR.

- Có giá trị chuẩn cho mọi tài liệu.
- Kiểm tra mọi đẳng thức kế toán.
- Kiểm tra chéo giữa tài liệu: cùng một chỉ tiêu in ở hai BCTC phải đọc ra cùng một số. Chỉ bảng cân
  đối đầu năm được phép khác, vì bị phân loại lại hoặc trình bày lại sau kiểm toán.
- Cột "điều chỉnh lại" / "trình bày lại" của HPG và VCB phải được gắn cờ.

### Lỗi tìm ra khi chạy bản đóng gói

Cả hai lỗi dưới đây đều có từ trước GĐ5 và cũng xảy ra ở bản dev. Mỗi lỗi giờ có test riêng.

- **Health check chập chờn.** Rust giữ kết nối rảnh 30 s, uvicorn chỉ giữ 5 s, nên cứ một lần health
  check lại có một lần hỏng và badge nhảy sang "Không ổn định". Sửa bằng cách cho sidecar giữ kết nối
  rảnh 60 s.
- **Sidecar không tự thoát.** Khi đóng app, sidecar nhận lệnh tắt nhưng không thoát, và bị giết sau
  3 s. Nguyên nhân là lỗi asyncio của CPython 3.12 trên Windows, khi kết nối bị reset lúc đang đóng.
  Đã vá có giới hạn trong `platform_tweaks.py`.

## Hệ quả

- **Phát hành:** bộ cài được đăng qua GitHub Releases của repo private `spinxstock-releases`, tách
  khỏi repo mã nguồn.
- **Giấy phép:** bộ cài kèm PyMuPDF (AGPL-3.0, hoặc giấy phép thương mại của Artifex), nên chỉ phát
  hành private. Muốn phát hành công khai thì phải chọn một trong ba cách:
  - công khai mã nguồn theo AGPL;
  - thay PyMuPDF bằng thư viện có giấy phép dễ dãi, ví dụ pypdfium2;
  - mua giấy phép thương mại.

  (Quyết định ngày 2026-12-17: tạm giữ private.) Các thư viện còn lại dùng MIT, BSD hoặc Apache. Nếu
  phát hành rộng hơn, cần kèm thêm thông báo bản quyền của bên thứ ba.
- `build-release.ps1` remap đường dẫn của máy build (`--remap-path-prefix`), rồi kiểm tra exe không còn
  chứa tên người dùng Windows.
- Bộ cài chưa ký số, nên Windows SmartScreen sẽ cảnh báo ở lần chạy đầu. Muốn ký thì cần chứng thư
  code signing; Tauri hỗ trợ qua `bundle.windows.certificateThumbprint`.
- WebView2: bộ cài dùng `downloadBootstrapper` mặc định. Windows 11 đã có sẵn WebView2.
- Bản phát hành chỉ chạy trên Windows x64.
- Lần đóng gói đầu tiên trên một máy, `tauri build` tự tải NSIS 3.13, `nsis_tauri_utils` và WiX 3.14
  từ GitHub (có kiểm tra hash) vào `%LOCALAPPDATA%\tauri`. Các lần sau dùng lại bản đã tải.
- Bundle MSI phải ghi vào `target\release\spinxstock.exe`. Không chạy E2E (hay mở bản release) trong
  lúc đang build, vì file sẽ bị khoá (os error 32).
- E2E cần BCTC mẫu (`samples/`, không nằm trong repo) và một bản build release. Thiếu mẫu thì test tự
  bỏ qua.
- Ba móc kiểm thử có trong cả bản phát hành. Chúng chỉ bật khi có biến môi trường, và không mở thêm
  quyền nào: dữ liệu vẫn nằm trên máy, key vẫn không tới webview.
