# Kiến trúc spinxstock

App desktop phân tích **cơ bản** cổ phiếu Việt Nam (HOSE/HNX/UPCOM), dùng cá nhân.

```
┌──────────────────────── Tauri v2 (một tiến trình) ────────────────────────┐
│  Webview: React + TypeScript                                              │
│    features/…  ──invoke/Channel──▶  lệnh Tauri                             │
│                                                                           │
│  Lõi Rust (src-tauri)                                                     │
│    commands/   lệnh cho webview (không lộ token)                          │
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
│  providers/  LLMProvider · EmbeddingProvider · MarketDataProvider         │
│  (GĐ2+) ingest BCTC, chỉ mục RAG, bộ tính chỉ số (pandas), agent + tools  │
└───────────────────────────────────────────────────────────────────────────┘
```

## Nguyên tắc dữ liệu (áp dụng ở mọi giai đoạn)

1. **Không bịa số.** Thiếu số liệu → `value: null`, `status: "missing"`; UI hiển thị “Chưa có dữ liệu”.
   `FinancialFact` từ chối mọi giá trị không có `sources`.
2. **Trích dẫn bắt buộc.** Mỗi số liệu mang `sources: SourceRef[]`: tài liệu (file, kỳ, trang, bảng, ô),
   API (provider, dataset, nguồn gốc KBS/VCI, thời điểm lấy) hoặc phép tính (`formula_id` + các fact đầu vào).
3. **LLM không làm toán.** Chỉ số được tính bằng pandas/numpy trong backend; LLM chỉ đọc kết quả có nguồn.
   Từ GĐ3, `GroundingCheck` đối chiếu mọi con số trong báo cáo với dữ liệu đã có nguồn.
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
| `db/` | SQLite (GĐ2) |
| `vectors/` | chỉ mục vector, ghi rõ model embedding đã dùng |
| `documents/` | file gốc, đặt tên theo SHA-256 |
| `models/` | model embedding/LLM cục bộ |
| `logs/` | `app.YYYY-MM-DD.log` (Rust, JSON, giữ 14 ngày; gồm cả log stderr của Python) |

## Cấu hình

`pydantic-settings`: giá trị mặc định ← `settings.toml` ← biến môi trường `SPINX_*` (lồng bằng `__`,
ví dụ `SPINX_LLM__MODEL`). Mặc định LLM: Anthropic, `claude-opus-5-5`; có thể chuyển sang model cục bộ.
Mỗi agent có thể có profile riêng (`[llm.agents.<tên>]`), mỗi tool có cấu hình riêng (`[tools.<tên>]`).

## Logging

- Python: `structlog` JSON ra stderr → Rust chuyển vào file log dưới target `spinx_backend`.
- Rust: `tracing` (JSON ra file; thêm stdout dễ đọc ở bản debug).
- Mọi lời gọi tool của agent (GĐ3) được log đầy đủ (tên, tham số, thời gian, kết quả, nguồn) và
  phát thành sự kiện `tool.call` / `tool.result` cho UI; runner demo của GĐ1 đã dùng đúng định dạng này.

## Lộ trình

| GĐ | Nội dung |
|---|---|
| 1 | Kiến trúc, hợp đồng IPC, vòng đời sidecar, demo stream (**xong**) |
| 2 | Dữ liệu thị trường (vnstock), ingest + bóc tách BCTC, bộ tính chỉ số |
| 3 | Agent (Claude + tools), RAG, kiểm tra trích dẫn/số liệu |
| 4 | Giao diện thật: watchlist, tài liệu, dashboard, báo cáo, cài đặt (API key, model) |
| 5 | Đóng gói (PyInstaller sidecar + NSIS/MSI), kiểm thử tổng thể |

Quyết định kiến trúc: [`docs/adr/`](adr/). Giao thức: [`ipc-protocol.md`](ipc-protocol.md).
