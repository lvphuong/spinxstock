# spinx-backend (Python sidecar)

Tiến trình Python chạy cạnh app Tauri. Rust khởi động nó, gửi một dòng JSON bootstrap qua stdin
và nói chuyện qua HTTP + SSE trên `127.0.0.1`. Đặc tả: [`../docs/ipc-protocol.md`](../docs/ipc-protocol.md).

## Lệnh thường dùng

```powershell
uv sync                                   # tạo .venv và cài dependency
uv run pytest                             # chạy test
uv run ruff check; uv run ruff format --check
uv run mypy src                           # strict mode (cấu hình trong pyproject.toml)
uv run python -m spinx_backend.tools.export_schema   # sinh lại contracts/schema/*.json
```

Nhóm dev cài cả `spinx-server` (thư mục `../server`, editable) để `tests/test_team_server.py` chạy
máy chủ nhóm thật trong tiến trình. Gói này không bao giờ được đóng vào sidecar. Test đó cần
Postgres thử và tự bỏ qua khi thiếu biến `SPINX_SERVER_TEST_DATABASE_URL` (cách bật: xem
[`../server/README.md`](../server/README.md)).

## Chạy độc lập để debug (attach mode)

```powershell
$env:SPINX_BACKEND_TOKEN = "dev-token-dev-token-dev-token-0000"   # >= 32 ký tự
uv run python -m spinx_backend --standalone --port 8765 --data-dir ..\data
```

Sau đó đặt `SPINX_BACKEND_URL=http://127.0.0.1:8765` và cùng `SPINX_BACKEND_TOKEN` trước khi chạy
`pnpm tauri dev`: app sẽ nối vào backend này thay vì tự spawn. Swagger UI có ở `/docs` trong chế độ này.

## Cấu trúc

| Thư mục | Vai trò |
|---|---|
| `contracts/` | Model Pydantic: nguồn duy nhất của hợp đồng dữ liệu (sinh JSON Schema → TS/Rust) |
| `api/` | Router FastAPI (`/v1/...`) |
| `tasks/` | `TaskManager` (run agent, job ingest, buffer event, huỷ) và runner demo |
| `providers/` | Interface `LLMProvider`, `EmbeddingProvider`, `MarketDataProvider` |
| `bootstrap.py` | Đọc bootstrap stdin, bind socket, in dòng `SPINX_READY`, dây sinh tồn stdin |
