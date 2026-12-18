# Giao thức IPC — protocol v1

Webview (React) ⇄ **lõi Rust (Tauri)** ⇄ **sidecar Python (FastAPI)**. Webview không bao giờ nói
chuyện trực tiếp với Python: mọi lời gọi đi qua lệnh Tauri, token xác thực chỉ nằm trong tiến trình Rust.

Kiểu dữ liệu của mọi thông điệp được định nghĩa trong package `spinx_contracts`
(`packages/spinx-contracts/`) và sinh ra `contracts/schema/contracts.schema.json` (xem [`contracts/README.md`](../contracts/README.md)).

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
| `POST /v1/runs` | `RunRequest` {kind: demo\|analysis, question, ticker?, options} (kind `ingest`/`index` chỉ tạo qua `/v1/documents`) | 202 `RunCreated` {task_id} |
| `GET /v1/runs/{id}` | — | `RunStatus` |
| `POST /v1/runs/{id}/cancel` | — | `RunStatus`; 409 `TASK_FINISHED` nếu đã kết thúc |
| `GET /v1/runs/{id}/events` | `Last-Event-ID` hoặc `?after=<seq>` | luồng SSE (mục 3) |

`kind: "analysis"` (GĐ3) chạy agent phân tích cho `ticker` với câu hỏi `question`;
`options.agent_profile` chọn mục `[agents.<tên>]` trong cài đặt (không có → 422),
`options.document_ids` giới hạn phạm vi tìm trong tài liệu. Xem ADR 0008.

**Dữ liệu (GĐ2)**

| Endpoint | Vào | Ra |
|---|---|---|
| `POST /v1/documents` | `DocumentIngestRequest` {path (tuyệt đối, PDF/.xlsx/.xlsm), ticker?, full_scan} | 202 `RunCreated`; theo dõi tại `/v1/runs/{id}/events` (`job.progress` theo các stage `hashing`, `reading`, `saving`, rồi `indexing` từng trang và `embedding` (GĐ3); `artifact.created` kind `document` khi xong, tiêu đề có ghi chú nếu chỉ mục/vector chưa tạo được) |
| `GET /v1/documents?ticker=` | — | `DocumentListItem[]` {meta, index {chunks, vectors, embedding_model}, fact_count} (GĐ4) |
| `GET /v1/documents/{id}` | — | `DocumentDetail` {meta, warnings, facts, index} |
| `DELETE /v1/documents/{id}` | — | 204; xoá cả file gốc đã lưu và cache OCR |
| `POST /v1/documents/{id}/index` | — | 202 `RunCreated` (kind `index`, GĐ4): đọc lại toàn văn và tạo lại chỉ mục/vector với model embedding hiện tại; 404 nếu không có tài liệu hoặc file gốc |
| `GET /v1/documents/{id}/pages/{page}?dpi=72..200` | mặc định 120 | `image/png` của trang PDF (xem trang gốc khi bấm trích dẫn); 404 trang/file không có, 422 nếu không phải PDF |
| `GET /v1/financials/{ticker}?scope=consolidated\|separate` | — | `FinancialsView`: một fact cho mỗi (chỉ tiêu, kỳ), chọn theo thứ tự ưu tiên trong `storage/db.py` |
| `GET /v1/analytics/{ticker}?scope=&valuation=true` | — | `MetricSet`; mỗi `Metric` có `formula`, `ComputedSource` (các fact đầu vào), trạng thái |
| `GET /v1/market/status` | — | `MarketStatus` {provider, configured, message} |
| `GET /v1/market/{ticker}/prices?start&end&refresh` | ngày ISO; tối đa 10 năm | `PriceBarEOD[]` (cache SQLite trước, thiếu mới gọi DNSE) |
| `GET /v1/market/{ticker}/foreign?start&end&refresh` | tối đa 120 ngày | `ForeignTradingDay[]` |
| `GET /v1/market/{ticker}/profile?refresh` | — | `CompanyProfile` (cache 7 ngày) |

Lỗi dữ liệu thị trường: chưa có key → 409 `PROVIDER_UNAVAILABLE`; DNSE giới hạn tần suất → 429
`RATE_LIMITED`; lỗi khác từ DNSE → 502 `PROVIDER_UNAVAILABLE` (`retryable` theo mã lỗi).

**Báo cáo phân tích (GĐ3)**

| Endpoint | Vào | Ra |
|---|---|---|
| `GET /v1/reports?ticker=` | — | `ReportSummary[]` {id, ticker, title, created_at, provider, model, grounding_passed, citation_count}, mới nhất trước |
| `GET /v1/reports/{id}` | — | `Report` {facts, analysis, risks_disclaimer (đã nối lời miễn trừ), citations, grounding} |
| `DELETE /v1/reports/{id}` | — | 204 |

Một run `analysis` kết thúc bằng `artifact.created` (kind `report`, `artifact_id` = id báo cáo) rồi
`run.completed` {usage (tổng token mọi lượt), report_id}. Lỗi LLM: model từ chối → `run.failed`
`VALIDATION_ERROR`; provider lỗi/giới hạn tần suất → `PROVIDER_UNAVAILABLE` (`retryable`).

**Watchlist và cài đặt (GĐ4)**

| Endpoint | Vào | Ra |
|---|---|---|
| `GET /v1/watchlist?refresh=` | `refresh=true`: lấy hồ sơ + 14 ngày giá qua DNSE trước (khi có key) | `WatchlistItem[]` {ticker, added_at, name_vi, exchange, industry, last_close {date, close, previous_close, change_pct, sources}, key_metrics (P/E, P/B, ROE, ROA, tăng trưởng DT/LNST, nợ vay/VCSH), latest_period, document_count, latest_report, notes} |
| `PUT /v1/watchlist/{ticker}` | — | 201 khi thêm mới, 200 nếu đã có; tối đa 60 mã (422) |
| `DELETE /v1/watchlist/{ticker}` | — | 204; 404 nếu không có |
| `GET /v1/settings` | — | `SettingsView` {settings (llm, embeddings, rag, market đang hiệu lực), defaults, env_overrides (khoá bị `SPINX_*` ghi đè), config_path, data_dir, vector_models} |
| `PUT /v1/settings` | `EditableSettings` | `SettingsView`; ghi `settings.toml` (chỉ giá trị khác mặc định, giữ nguyên các mục khác) rồi nạp lại provider cho các run sau; file hỏng → 422 |

Mọi số trong watchlist mang nguồn như ở các endpoint khác: `last_close.sources` là hai phiên giá
dùng để tính `change_pct`, `key_metrics` là `Metric` có công thức và fact đầu vào.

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
- `message.delta` có `message_id` (step_id của lượt model): gom đoạn theo lượt. Bản báo cáo chính thức
  là artifact `report`; text stream chỉ để xem trực tiếp (một lượt sửa sau kiểm tra số liệu sẽ có
  `message_id` khác).
- Run `analysis`: mỗi lượt model là step `planning` (kèm `thinking.summary`), mỗi lời gọi công cụ là
  step `tool` (`tool.call` → `tool.result`), bước kiểm tra số liệu là step `validation` (outcome
  `error` nếu chưa đạt).

## 4. Lệnh Tauri (webview → Rust)

| Lệnh | Tham số (JS) | Kết quả |
|---|---|---|
| `sidecar_status` | — | `SidecarStatus` |
| `sidecar_restart` | — | `SidecarStatus` (dừng hẳn rồi khởi động lại, reset ngân sách restart) |
| `start_run` | `request: RunRequest`, `onEvent: Channel` | `task_id` |
| `follow_run` | `taskId`, `onEvent: Channel` | — (theo dõi task đã tạo qua `api_request`, ví dụ ingest/index) |
| `cancel_run` | `taskId` | `RunStatus` |
| `api_request` | `method`, `path`, `query?`, `body?` | JSON của endpoint (GĐ4) |
| `document_page` | `documentId`, `page`, `dpi?` | PNG (byte thô, `tauri::ipc::Response`) |
| `secret_status` | — | `SecretStatus[]` {account, stored, from_env} — không bao giờ trả giá trị key |
| `set_secret` / `delete_secret` | `account`, `value` / `account` | `SecretStatus[]` |
| `pick_document_files` | — | đường dẫn tuyệt đối người dùng chọn (hộp thoại Windows mở từ Rust; lọc PDF/xlsx/xlsm) |

Lỗi của lệnh luôn là `ErrorBody` (wrapper TS: `IpcError` trong `src/ipc/errors.ts`).

`api_request` chỉ cho qua các route trong danh sách trắng `src-tauri/src/api_routes.rs`: khớp method
và từng đoạn path (mã CK `[A-Z0-9]{3,10}`, id tài liệu 64 hex, id báo cáo `rpt_` + 16 hex, id task 32 hex).
Không có trong danh sách: `shutdown`, tạo run, luồng sự kiện, huỷ, ảnh trang (mỗi thứ có lệnh riêng hoặc
không mở cho webview). Tham số query: khoá `[a-z_]{1,32}`, giá trị vô hướng, chuỗi ≤ 200 ký tự.

Key lưu ở Windows Credential Manager (`set_secret`) chỉ được đọc khi spawn sidecar; sau khi đổi key,
UI gọi `sidecar_restart` để áp dụng (Rust đọc lại keyring trước mỗi lần spawn).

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
- Kết nối HTTP được dùng lại. Rust bỏ kết nối rảnh sau 30 s (`POOL_IDLE_TIMEOUT`), còn sidecar giữ kết
  nối rảnh 60 s (`KEEP_ALIVE_S`). Client phải luôn bỏ kết nối trước server. Mặc định 5 s của uvicorn
  trùng với chu kỳ health check, nên cứ một lần kiểm tra lại có một lần hỏng (GĐ5,
  `test_idle_connection_outlives_the_health_interval`).
- Sidecar phải tự thoát trong 3 s sau `POST /v1/shutdown`. Trên Windows, CPython 3.12 có lỗi: nếu
  client reset kết nối đúng lúc uvicorn đóng kết nối, `Server.wait_closed()` treo mãi, và Rust phải
  giết sidecar. `platform_tweaks.patch_proactor_connection_lost` vá lỗi này. E2E kiểm tra log không có
  `sidecar_force_kill`.

## 6. Chế độ phát triển

| Biến môi trường | Tác dụng |
|---|---|
| `SPINX_BACKEND_URL` + `SPINX_BACKEND_TOKEN` | **attach**: không spawn, nối vào backend chạy tay (chỉ loopback, token ≥ 32) |
| `SPINX_BACKEND_CMD` | mảng JSON lệnh khởi động thay thế, ví dụ `["python","-m","spinx_backend"]` |
| `SPINX_LOG` | bộ lọc log của Rust (`info`, `debug`, `spinxstock_lib=trace`…) |
| `SPINX_DATA_DIR` | thư mục dữ liệu thay cho `%APPDATA%\com.spinxstock.app` (kiểm thử, hồ sơ riêng) |
| `SPINX_CREDENTIAL_STORE=off` | không đọc/ghi Windows Credential Manager; key chỉ lấy từ biến `SPINX_<ACCOUNT>` (vd. `SPINX_ANTHROPIC_API_KEY`) |
| `SPINX_TEST_PICK_FILES` | mảng JSON đường dẫn; `pick_document_files` trả về mảng này thay vì mở hộp thoại (kiểm thử tổng thể) |

Mặc định, bản debug chạy `uv run --project backend-python python -m spinx_backend`. Bản phát hành chạy
`<thư mục tài nguyên>\sidecar\spinx-backend.exe`, tức sidecar PyInstaller mà `tauri.release.conf.json`
chép vào bộ cài. Xem [ADR 0010](adr/0010-packaging-and-e2e.md).

**Backend chạy tay dùng key đã lưu.** `python -m spinx_backend --standalone --stored-keys` (và
`python -m spinx_backend.tools.cli --stored-keys …`) đọc key mà app đã lưu trong Credential Manager. Nếu
không thấy thì đọc biến `SPINX_<ACCOUNT>`. Lệnh chỉ in tên key, không in giá trị. Không có cờ này thì
backend chạy tay không nạp key nào.

**Giao diện trong trình duyệt (không có Tauri).** Khi không có `__TAURI_INTERNALS__`, `src/ipc/web.ts`
gọi `/v1/*` cùng origin; Vite (`vite.config.ts`) chuyển tiếp tới backend chạy tay và tự gắn token, nên
token không vào trang. Lệnh chỉ có ở desktop (key, chọn file) báo lỗi rõ ràng:

```
# terminal 1
SPINX_BACKEND_TOKEN=<≥32 ký tự> uv run python -m spinx_backend --standalone --port 8765 --data-dir <thư mục>
# terminal 2 (frontend-rust)
SPINX_BACKEND_URL=http://127.0.0.1:8765 SPINX_BACKEND_TOKEN=<như trên> pnpm dev   # mở http://localhost:1420
```

## 7. Quy tắc tiến hoá

- Thêm trường tuỳ chọn hoặc loại sự kiện mới: giữ `protocol: 1`, sinh lại hợp đồng.
- Đổi nghĩa/xoá trường, đổi handshake: tăng `PROTOCOL_VERSION` ở cả `contracts/system.py` và
  `sidecar/handshake.rs` (test Rust kiểm tra hai bên khớp nhau qua schema).
