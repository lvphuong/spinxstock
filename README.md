# spinxstock

App desktop phân tích **cơ bản** cổ phiếu Việt Nam (HOSE/HNX/UPCOM): đọc BCTC, lấy dữ liệu thị trường,
tính chỉ số bằng pandas và để agent AI viết phân tích **có trích dẫn nguồn**, không bịa số.
Dùng cho mục đích cá nhân; thông tin chỉ để tham khảo, không phải khuyến nghị đầu tư.

**Trạng thái:** đã xong 5 giai đoạn: kiến trúc, dữ liệu và BCTC, agent, giao diện, đóng gói và kiểm
thử tổng thể. Lộ trình ở [`docs/architecture.md`](docs/architecture.md).

| Thư mục | Nội dung |
|---|---|
| `frontend-rust/` | Tauri v2: lõi Rust (`src-tauri/`) + giao diện React/TS (`src/`) |
| `backend-python/` | Sidecar Python (FastAPI, Pydantic): API, tác vụ, provider, (sau này) BCTC/agent |
| `packages/spinx-contracts/` | Package `spinx_contracts`: model Pydantic của mọi hợp đồng dữ liệu, dùng chung cho sidecar và máy chủ nhóm |
| `contracts/` | JSON Schema/OpenAPI sinh từ Pydantic: hợp đồng chung cho Python, Rust, TS |
| `server/` | Máy chủ nhóm tuỳ chọn (FastAPI + PostgreSQL); app chạy độc lập không cần nó. Xem [`server/README.md`](server/README.md) |
| `docs/` | [Kiến trúc](docs/architecture.md), [giao thức IPC](docs/ipc-protocol.md), [ADR](docs/adr/) |
| `scripts/` | `gen-contracts.ps1`: sinh lại hợp đồng · `build-release.ps1`: build bản phát hành + bộ cài |

## Yêu cầu

Windows 10/11, Rust (MSVC) + VS Build Tools, WebView2, Python 3.12–3.13, [uv](https://docs.astral.sh/uv/),
Node 20+ và pnpm.

## Chạy bản phát triển

```powershell
cd backend-python; uv sync; cd ..
cd frontend-rust; pnpm install
pnpm tauri dev          # Rust tự khởi động backend qua `uv run`
```

Khi badge **Backend: Sẵn sàng** hiện ở góc trên:

1. Vào **Cài đặt** để nhập key: DNSE (giá, hồ sơ), Anthropic (hoặc chọn model cục bộ Ollama), và
   Voyage nếu dùng embedding qua API. Sau đó bấm **Khởi động lại backend**.
2. Vào **Tài liệu**, nạp BCTC PDF/Excel (chọn file hoặc kéo thả).
3. Vào **Watchlist**, thêm mã, rồi mở **Doanh nghiệp** để xem tổng quan, BCTC và chỉ số. Bấm vào
   một con số để xem nguồn và trang gốc.
4. Vào **Phân tích AI** để chạy agent và đọc báo cáo có trích dẫn.

Có thể xem giao diện trong trình duyệt với backend chạy tay (không cần Tauri): xem mục 6 của
[`docs/ipc-protocol.md`](docs/ipc-protocol.md).

> Trong Git Bash, `link.exe` của Git có thể che linker MSVC: chạy `cargo` từ PowerShell.

Debug backend riêng (attach mode): xem [`backend-python/README.md`](backend-python/README.md).

## Kiểm tra

```powershell
# Python
cd backend-python
uv run ruff check; uv run ruff format --check; uv run mypy src tests; uv run pytest

# Rust
cd frontend-rust/src-tauri
cargo fmt --check; cargo clippy --all-targets --all-features -- -D warnings; cargo test
cargo test --features sidecar-it --test sidecar_it -- --test-threads=1   # spawn Python thật

# Giao diện
cd frontend-rust
pnpm typecheck; pnpm test

# Hợp đồng đồng bộ
./scripts/gen-contracts.ps1 -Check
```

Các test trên BCTC thật (`tests/test_samples.py`) và kiểm thử tổng thể cần bộ BCTC mẫu trong `samples/`.
Thư mục này không nằm trong repo. Cách chuẩn bị:

1. Tải BCTC công khai của FPT, HPG, VCB, TCB từ trang quan hệ cổ đông của từng doanh nghiệp, đặt theo
   dạng `samples/bctc/<MÃ>/<KỲ>/<file>.pdf`, ví dụ `samples/bctc/HPG/2025FY/…`.
2. Tạo cache OCR một lần:

   ```powershell
   uv run python -m spinx_backend.tools.ocr_samples ../samples/bctc --cache ../samples/.ocr-cache
   ```

Thiếu mẫu thì các test này tự bỏ qua.

## Build bản phát hành

```powershell
powershell -ExecutionPolicy Bypass -File scripts\build-release.ps1
```

Script lần lượt:

1. kiểm tra số phiên bản khớp nhau;
2. đóng gói sidecar Python bằng PyInstaller vào `backend-python/dist/spinx-backend/`;
3. kiểm thử bản exe đóng gói, gồm cả nạp một BCTC có OCR thật;
4. build app Tauri cùng bộ cài NSIS và MSI;
5. in đường dẫn và SHA-256 của bộ cài.

Bộ cài nằm ở `frontend-rust/src-tauri/target/release/bundle/`. Bộ cài NSIS cài cho người dùng hiện tại,
không cần quyền admin. Bản build chưa ký số, nên Windows SmartScreen sẽ cảnh báo ở lần chạy đầu. Chi tiết
ở [ADR 0010](docs/adr/0010-packaging-and-e2e.md).

## Kiểm thử tổng thể (E2E)

```powershell
cd frontend-rust
pnpm e2e                 # chạy src-tauri/target/release/spinxstock.exe (build ở bước trên)
```

Playwright khởi động app thật và điều khiển cửa sổ WebView2 qua cổng DevTools; không tải trình duyệt.
Mỗi lần chạy dùng:

- thư mục dữ liệu và profile WebView2 tạm;
- Credential Manager bị tắt;
- một model giả lập thay cho Claude, nên không tốn phí.

Vì vậy kiểm thử không đụng dữ liệu hay key thật, và chạy được khi app thật đang mở.

Các bước được kiểm tra:

1. sidecar sẵn sàng;
2. nạp BCTC;
3. mở trang PDF gốc của một con số;
4. phân tích AI qua kiểm tra số liệu;
5. lưu cài đặt;
6. khởi động lại backend;
7. đóng app sạch.

`SPINX_E2E_APP` chọn file exe khác; `SPINX_E2E_KEEP=1` giữ lại thư mục tạm để xem log.

Log: `%APPDATA%\com.spinxstock.app\logs\app.YYYY-MM-DD.log` (gồm cả log của backend Python).
