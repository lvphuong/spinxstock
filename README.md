# spinxstock

App desktop phân tích **cơ bản** cổ phiếu Việt Nam (HOSE/HNX/UPCOM): đọc BCTC, lấy dữ liệu thị trường,
tính chỉ số bằng pandas và để agent AI viết phân tích **có trích dẫn nguồn**, không bịa số.
Dùng cho mục đích cá nhân; thông tin chỉ để tham khảo, không phải khuyến nghị đầu tư.

**Trạng thái:** Giai đoạn 1 — kiến trúc, hợp đồng IPC, vòng đời sidecar, demo stream.

| Thư mục | Nội dung |
|---|---|
| `frontend-rust/` | Tauri v2: lõi Rust (`src-tauri/`) + giao diện React/TS (`src/`) |
| `backend-python/` | Sidecar Python (FastAPI, Pydantic): API, tác vụ, provider, (sau này) BCTC/agent |
| `contracts/` | JSON Schema/OpenAPI sinh từ Pydantic: hợp đồng chung cho Python, Rust, TS |
| `docs/` | [Kiến trúc](docs/architecture.md), [giao thức IPC](docs/ipc-protocol.md), [ADR](docs/adr/) |
| `scripts/` | `gen-contracts.ps1`: sinh lại hợp đồng |

## Yêu cầu

Windows 10/11, Rust (MSVC) + VS Build Tools, WebView2, Python 3.12–3.13, [uv](https://docs.astral.sh/uv/),
Node 20+ và pnpm.

## Chạy bản phát triển

```powershell
cd backend-python; uv sync; cd ..
cd frontend-rust; pnpm install
pnpm tauri dev          # Rust tự khởi động backend qua `uv run`
```

Badge **Backend: Sẵn sàng** ở góc trên → vào mục **Agent**, bấm **Chạy demo** để xem sự kiện chạy
từ Python qua Rust về giao diện theo thời gian thực (dữ liệu demo, không phải dữ liệu thật).

> Trong Git Bash, `link.exe` của Git có thể che linker MSVC: chạy `cargo` từ PowerShell.

Debug backend riêng (attach mode): xem [`backend-python/README.md`](backend-python/README.md).

## Kiểm tra

```powershell
# Python
cd backend-python
uv run ruff check; uv run ruff format --check; uv run mypy src tests; uv run pytest

# Rust
cd frontend-rust/src-tauri
cargo fmt --check; cargo clippy --all-targets -- -D warnings; cargo test
cargo test --features sidecar-it --test sidecar_it -- --test-threads=1   # spawn Python thật

# Giao diện
cd frontend-rust
pnpm typecheck; pnpm test

# Hợp đồng đồng bộ
./scripts/gen-contracts.ps1 -Check
```

Log: `%APPDATA%\com.spinxstock.app\logs\app.YYYY-MM-DD.log` (gồm cả log của backend Python).
