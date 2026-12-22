# Kiến trúc spinxstock

App desktop phân tích **cơ bản** cổ phiếu Việt Nam (HOSE/HNX/UPCOM), dùng cá nhân.

```
┌──────────────────────── Tauri v2 (một tiến trình) ────────────────────────┐
│  Webview: React + TypeScript                                              │
│    features/…  ──invoke/Channel──▶  lệnh Tauri                             │
│                                                                           │
│  Lõi Rust (src-tauri)                                                     │
│    commands/   lệnh cho webview (không lộ token)                          │
│    api_routes.rs  danh sách trắng route cho api_request                   │
│    sidecar/    spawn, handshake, health, restart, Job Object              │
│    backend_client.rs  HTTP client (reqwest, chỉ loopback)                 │
│    sse.rs      đọc SSE, kiểm tra envelope, nối lại, đẩy về Channel        │
│    secrets.rs  API key ← Windows Credential Manager                       │
└──────────────┬────────────────────────────────────────────────────────────┘
               │ stdin bootstrap / stdout SPINX_READY / HTTP + SSE 127.0.0.1
┌──────────────▼──────────── Sidecar Python (spinx_backend) ────────────────┐
│  api/        FastAPI /v1/…                                                │
│  tasks/      TaskManager: run agent, job ingest, buffer sự kiện, huỷ       │
│  contracts/  Pydantic: nguồn duy nhất của hợp đồng dữ liệu                │
│  providers/  LLMProvider · EmbeddingProvider · MarketDataProvider (DNSE)  │
│  documents/  PDF/Excel → OCR → bảng → chuẩn hoá → đẳng thức → fact        │
│  analytics/  bộ tính chỉ số (pandas/NumPy) · storage/ SQLite             │
│  rag/        chia đoạn theo trang · FTS5 + vector · tìm kết hợp (RRF)     │
│  agent/      tools · sổ trích dẫn · calc · kiểm tra số liệu (grounding)   │
└───────────────────────────────────────────────────────────────────────────┘
```

## Nguyên tắc dữ liệu (áp dụng ở mọi giai đoạn)

1. **Không bịa số.** Thiếu số liệu → `value: null`, `status: "missing"`; UI hiển thị “Chưa có dữ liệu”.
   `FinancialFact` từ chối mọi giá trị không có `sources`.
2. **Trích dẫn bắt buộc.** Mỗi số liệu mang `sources: SourceRef[]`: tài liệu (file, kỳ, trang, bảng, ô),
   API (provider, dataset, nguồn gốc, tham số, thời điểm lấy) hoặc phép tính (`formula_id` + các fact đầu vào).
3. **LLM không làm toán.** Chỉ số được tính bằng pandas/numpy trong backend; LLM chỉ đọc kết quả có nguồn.
   Từ GĐ3, agent chỉ được tính qua công cụ `calc` trên mã trích dẫn, và `GroundingCheck` đối chiếu
   mọi con số trong báo cáo với dữ liệu đã truy xuất (ADR 0008).
4. **Tách bạch:** `Report` có đúng ba phần: dữ kiện → phân tích → rủi ro + tuyên bố miễn trừ.
5. **Tiền tệ là chuỗi thập phân, đơn vị VND** (`DecimalStr`) để không mất chính xác khi qua JS (> 2^53).
   Đơn vị gốc trên BCTC (“triệu đồng”, “tỷ đồng”) được giữ ở `original_unit` / `original_text`.
6. Chế độ kế toán được ghi rõ: `TT200_2014`, `TT99_2025` (hiệu lực từ 01/01/2026), `BANK_SBV`,
   `SECURITIES_TT334`, `INSURANCE`, `UNKNOWN`; mẫu doanh nghiệp/ngân hàng/chứng khoán được phân biệt.

## Thư mục dữ liệu

`%APPDATA%\com.spinxstock.app\` (Rust quyết định, truyền cho Python qua bootstrap):

| Thư mục | Nội dung |
|---|---|
| `config/settings.toml` | cấu hình (LLM, agent profile, embeddings, market, tools). **Không chứa API key** |
| `db/spinx.sqlite` | tài liệu, fact đã bóc tách, cache giá/khối ngoại/hồ sơ, đoạn văn + FTS5 + vector (ghi rõ `model_id` embedding), báo cáo phân tích, sổ giao dịch danh mục (chỉ ở máy này, [`portfolio.md`](portfolio.md)) (WAL) |
| `vectors/` | dự phòng (GĐ3 lưu vector trong SQLite) |
| `documents/` | file gốc `<sha256>.pdf\|.xlsx`; `.ocr-cache/<sha256>/` kết quả OCR từng trang |
| `models/` | model embedding/LLM cục bộ |
| `logs/` | `app.YYYY-MM-DD.log` (Rust, JSON, giữ 14 ngày; gồm cả log stderr của Python) |

## Cấu hình

`pydantic-settings`: giá trị mặc định ← `settings.toml` ← biến môi trường `SPINX_*` (lồng bằng `__`,
ví dụ `SPINX_LLM__MODEL`). Mặc định LLM: Anthropic, `claude-opus-5-5`; có thể chuyển sang model cục bộ.
Mỗi agent có thể có profile riêng (`[agents.<tên>]`: provider, model, effort, max_tokens), mỗi tool có
cấu hình riêng (`[tools.<tên>]`: enabled, timeout_s). Model cục bộ: `[llm] local_model`, `local_num_ctx`
(Ollama). Embedding: `[embeddings] provider = "local"` (bge-m3 qua Ollama) hoặc `"api"` (Voyage). RAG: `[rag]`.
Fallback phía máy chủ khi Claude từ chối vì chính sách: `[llm] fallbacks = true` (mặc định).

## Logging

- Python: `structlog` JSON ra stderr → Rust chuyển vào file log dưới target `spinx_backend`.
- Rust: `tracing` (JSON ra file; thêm stdout dễ đọc ở bản debug).
- Mọi lời gọi tool của agent (GĐ3) được log đầy đủ (tên, tham số, thời gian, kết quả, nguồn) và
  phát thành sự kiện `tool.call` / `tool.result` cho UI; runner demo của GĐ1 đã dùng đúng định dạng này.

## Lộ trình

| GĐ | Nội dung |
|---|---|
| 1 | Kiến trúc, hợp đồng IPC, vòng đời sidecar, demo stream (**xong**) |
| 2 | Dữ liệu thị trường (DNSE OpenAPI), ingest + bóc tách BCTC (PDF/OCR/Excel), bộ tính chỉ số (**xong**) |
| 3 | Agent (Claude/Ollama + tools), RAG, kiểm tra trích dẫn/số liệu (**xong**) |
| 4 | Giao diện thật: watchlist, doanh nghiệp (tổng quan/BCTC/chỉ số), tài liệu, phân tích AI + báo cáo, cài đặt (API key, model) (**xong**) |
| 5 | Đóng gói (PyInstaller sidecar + NSIS/MSI), kiểm thử tổng thể trên app thật, hồi quy trên BCTC FPT/HPG/VCB/TCB ([ADR 0010](adr/0010-packaging-and-e2e.md)) (**xong**) |

### Máy chủ nhóm (tuỳ chọn)

Một máy chủ dùng chung: Postgres + pgvector + kho file, truy cập qua HTTPS. Người dùng đăng nhập thì
được:

- cache và dùng chung BCTC đã bóc tách, giá, khối ngoại;
- dùng chung tài liệu gốc, chỉ mục RAG và báo cáo phân tích.

Không đăng nhập thì app chạy y như trên. Thiết kế: [ADR 0011](adr/0011-team-server.md),
[`team-server.md`](team-server.md).

| GĐ | Nội dung |
|---|---|
| S0 | Thiết kế (**xong**) |
| S1 | Chuẩn bị ở client, không đổi hành vi: migration SQLite, `extractor_version`, làm giàu `Report`/`Citation`, tách `spinx-contracts`, sửa lỗi `chunks_fts` và thứ tự `doc_period` (**xong**) |
| S2 | Máy chủ khung: schema + Alembic, auth, admin CLI, Docker Compose (sau nginx của VPS) (**xong**) |
| S3 | Tài liệu / fact set / chunk qua API, client `team/` + outbox, đăng nhập trong Cài đặt (**xong**) |
| S4 | Dữ liệu thị trường qua máy chủ (**xong**) |
| S5 | Chia sẻ báo cáo, tab "Báo cáo nhóm" (**xong**) |
| S6 | Tìm kiếm hybrid trên máy chủ (agent tìm được toàn kho nhóm khi đã đăng nhập), worker nhúng tuỳ chọn, tìm báo cáo nhóm (**xong**) |
| S7 | Tài liệu triển khai VPS, sao lưu/khôi phục thử, rà soát bảo mật, E2E hai máy (**xong phần trong repo**; còn triển khai thật) |

### Danh mục đầu tư (local)

Sổ giao dịch trên máy này. Vị thế, giá vốn, lãi/lỗ và hiệu suất đều tính lại từ sổ, và mỗi mã đang
nắm có chỉ số cơ bản đi kèm. Dữ liệu danh mục không lên máy chủ nhóm và không vào LLM. Thiết kế:
[ADR 0012](adr/0012-portfolio-ledger.md), [`portfolio.md`](portfolio.md).

| GĐ | Nội dung |
|---|---|
| P0 | Thiết kế (**xong**) |
| P1 | Sổ giao dịch và vị thế: hợp đồng, migration v5, phát lại sổ, API, màn Danh mục (nắm giữ, giao dịch, nhập tay) (**xong**) |
| P2 | Nhập sao kê DNSE `.xlsx` (lịch sử lệnh, giao dịch tiền), CSV mẫu (xuất/nhập lại), xem trước và chống trùng (**xong**) |
| P3 | Hiệu suất (NAV, TWR, XIRR), chỉ số cơ bản gộp, thẻ vị thế trên màn Doanh nghiệp (**xong**) |

Quyết định kiến trúc: [`docs/adr/`](adr/). Giao thức: [`ipc-protocol.md`](ipc-protocol.md).
