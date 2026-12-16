# Giao thức IPC — protocol v1

Webview (React) ⇄ **lõi Rust (Tauri)** ⇄ **sidecar Python (FastAPI)**. Webview không bao giờ nói
chuyện trực tiếp với Python: mọi lời gọi đi qua lệnh Tauri, token xác thực chỉ nằm trong tiến trình Rust.

Kiểu dữ liệu của mọi thông điệp được định nghĩa trong `backend-python/src/spinx_backend/contracts/`
và sinh ra `contracts/schema/contracts.schema.json` (xem [`contracts/README.md`](../contracts/README.md)).

## 1. Khởi động (handshake)

```
Rust                                             Python (spinx_backend)
 │ spawn: uv run … python -m spinx_backend        │
 │   (Windows: gán vào Job Object KILL_ON_CLOSE)  │
 │── stdin: 1 dòng JSON BootstrapMessage ────────▶│ đọc tối đa 15 s, kiểm tra protocol
 │                                                │ bind 127.0.0.1:0 (SO_EXCLUSIVEADDRUSE)
 │                                                │ uvicorn chạy trên socket đó
 │◀─ stdout: SPINX_READY {"protocol":1,"port":…,"pid":…,"version":…}
 │   (stdout chỉ dành cho dòng này; log JSON ra stderr)
 │── GET /v1/health (Bearer token) ──────────────▶│
 │   → trạng thái Ready                           │
```

- `BootstrapMessage`: `protocol`, `auth_token` (≥ 32 ký tự, Rust sinh 32 byte ngẫu nhiên dạng hex),
  `data_dir`, `config_path`, `log_level`, `secrets` (API key lấy từ Windows Credential Manager).
- Rust chờ dòng `SPINX_READY` tối đa 30 s (120 s ở bản debug vì `uv run` có thể phải sync môi trường).
  Khác `protocol` → lỗi `ProtocolMismatch`, không thử lại vô ích.
- Mã thoát của Python: `0` tắt bình thường, `2` bootstrap sai/thiếu/khác protocol.

**Stdin là dây sinh tồn:** sau handshake Python tiếp tục đọc stdin; gặp EOF (Rust đóng pipe hoặc chết)
thì tự tắt. Trên Windows, Job Object còn đảm bảo cả cây tiến trình `uv → python` chết theo app.

## 2. HTTP API

Mọi request phải có `Authorization: Bearer <token>`. Header `X-Spinx-Protocol: 1` là tuỳ chọn; nếu gửi
mà khác phiên bản thì trả 400 `PROTOCOL_MISMATCH`. Chỉ lắng nghe trên `127.0.0.1`.

| Method & path | Thân / tham số | Trả về |
|---|---|---|
| `GET /v1/health` | — | `Health` {status, version, protocol, uptime_s, capabilities} |
| `POST /v1/shutdown` | — | 202; tiến trình tự thoát sau khi trả lời |
| `POST /v1/runs` | `RunRequest` {kind: demo\|analysis, question, ticker?, options} | 202 `RunCreated` {task_id} |
| `GET /v1/runs/{id}` | — | `RunStatus` |
| `POST /v1/runs/{id}/cancel` | — | `RunStatus`; 409 `TASK_FINISHED` nếu đã kết thúc |
| `GET /v1/runs/{id}/events` | `Last-Event-ID` hoặc `?after=<seq>` | luồng SSE (mục 3) |

Ở GĐ1, `kind: "analysis"` trả 501 `NOT_IMPLEMENTED`. Các nhóm endpoint dự kiến cho giai đoạn sau:
`/v1/documents`, `/v1/jobs/{id}/events`, `/v1/financials/{ticker}`, `/v1/market/...`,
`/v1/reports/{id}`, `/v1/settings/...`.

### Lỗi

Mọi lỗi có thân `ErrorBody` {code, message (tiếng Việt), detail?, retryable}. `code` là giá trị ổn định:

| code | HTTP | Ý nghĩa |
|---|---|---|
| `AUTH_INVALID` | 401 | thiếu/sai token |
| `PROTOCOL_MISMATCH` | 400 | khác phiên bản giao thức |
| `VALIDATION_ERROR` | 422/400 | dữ liệu vào sai schema |
| `NOT_FOUND` | 404 | không có task/tài nguyên |
| `TASK_FINISHED` | 409 | huỷ một task đã kết thúc |
| `NOT_IMPLEMENTED` | 501 | tính năng của giai đoạn sau |
| `PROVIDER_UNAVAILABLE`, `RATE_LIMITED` | — | (GĐ2+) nguồn dữ liệu/LLM lỗi hoặc bị giới hạn tần suất |
| `DATA_MISSING` | — | không có dữ liệu (UI hiển thị “Chưa có dữ liệu”) |
| `BACKEND_UNAVAILABLE` | — | (Rust) sidecar chưa sẵn sàng hoặc không gọi được |
| `STREAM_INTERRUPTED` | — | (Rust) mất luồng SSE sau khi đã thử nối lại |
| `INTERNAL` | 500 | lỗi không lường trước (chi tiết trong log) |

## 3. Luồng sự kiện (SSE)

```
retry: 1000

id: 1
event: run.started
data: {"task_id":"…","seq":1,"ts":"2026-12-16T08:00:00Z","payload":{"type":"run.started",…}}

: ping
```

- Mỗi sự kiện là một `TaskEvent` {task_id, seq, ts, payload}; `seq` bắt đầu từ 1, tăng liên tục, không lặp.
- `payload.type` (cũng là trường `event:` của SSE): `run.started`, `step.started`, `step.completed`,
  `thinking.summary`, `tool.call`, `tool.result`, `message.delta`, `artifact.created`, `job.progress`,
  và đúng **một** sự kiện kết thúc: `run.completed` | `run.failed` | `run.cancelled`.
- Server đóng luồng sau sự kiện kết thúc. Comment `: ping` mỗi 15 s để giữ kết nối.
- **Nối lại:** gửi `Last-Event-ID: <seq cuối đã nhận>` → server phát lại các sự kiện có `seq` lớn hơn
  từ buffer (tối đa 20 000 sự kiện/task, giữ 1 giờ sau khi kết thúc).
- `tool.result` mang `sources: SourceRef[]` (document/api/computed): nguồn này được dùng để trích dẫn.

## 4. Lệnh Tauri (webview → Rust)

| Lệnh | Tham số (JS) | Kết quả |
|---|---|---|
| `sidecar_status` | — | `SidecarStatus` |
| `sidecar_restart` | — | `SidecarStatus` (dừng hẳn rồi khởi động lại, reset ngân sách restart) |
| `start_run` | `request: RunRequest`, `onEvent: Channel` | `task_id` |
| `cancel_run` | `taskId` | `RunStatus` |

Lỗi của lệnh luôn là `ErrorBody` (wrapper TS: `IpcError` trong `src/ipc/errors.ts`).

- Sự kiện `sidecar://status` (payload `SidecarStatus`) phát mỗi lần trạng thái đổi:
  `starting → ready ⇄ degraded → restarting → …`, `failed` khi vượt ngân sách restart, `stopped` khi thoát app.
- `start_run` đẩy qua `Channel` các thông điệp `UiStreamMessage`:
  `{"kind":"event","event":TaskEvent}` hoặc `{"kind":"stream_error","error":ErrorBody}`.
  Rust kiểm tra envelope (task_id, seq), bỏ sự kiện trùng, tự nối lại tối đa 5 lần bằng `Last-Event-ID`.
  Sự kiện có thể đến **trước** khi promise của `start_run` resolve.

## 5. Vòng đời sidecar (Rust `sidecar/supervisor.rs`)

- Health check mỗi 5 s; lỗi → `degraded`; 3 lần lỗi liên tiếp hoặc tiến trình thoát → restart.
- Backoff 1 → 2 → 4 → … → 30 s; quá 5 lần trong 5 phút → `failed` (chỉ khởi động lại thủ công).
- Thoát app: `POST /v1/shutdown` → đóng stdin → chờ 3 s → terminate Job Object (kill cả cây).

## 6. Chế độ phát triển

| Biến môi trường | Tác dụng |
|---|---|
| `SPINX_BACKEND_URL` + `SPINX_BACKEND_TOKEN` | **attach**: không spawn, nối vào backend chạy tay (chỉ loopback, token ≥ 32) |
| `SPINX_BACKEND_CMD` | mảng JSON lệnh khởi động thay thế, ví dụ `["python","-m","spinx_backend"]` |
| `SPINX_LOG` | bộ lọc log của Rust (`info`, `debug`, `spinxstock_lib=trace`…) |

Mặc định: bản debug chạy `uv run --project backend-python python -m spinx_backend`; bản đóng gói
chạy `spinx-backend.exe` cạnh exe chính (làm ở GĐ5).

## 7. Quy tắc tiến hoá

- Thêm trường tuỳ chọn hoặc loại sự kiện mới: giữ `protocol: 1`, sinh lại hợp đồng.
- Đổi nghĩa/xoá trường, đổi handshake: tăng `PROTOCOL_VERSION` ở cả `contracts/system.py` và
  `sidecar/handshake.rs` (test Rust kiểm tra hai bên khớp nhau qua schema).
