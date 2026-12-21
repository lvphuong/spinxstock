# Máy chủ nhóm spinxstock — thiết kế

Quyết định và lý do: [ADR 0011](adr/0011-team-server.md). Tài liệu này mô tả chi tiết để triển khai
theo các giai đoạn S1–S7 ở mục 9.

Phạm vi: một nhóm nhỏ nội bộ dùng chung một máy chủ để:

- cache dữ liệu: BCTC đã bóc tách, giá EOD, khối ngoại, hồ sơ doanh nghiệp;
- chia sẻ tài liệu gốc, chỉ mục RAG và báo cáo phân tích theo mã.

Đăng nhập là tuỳ chọn.

## 1. Nguyên tắc

1. **Chế độ độc lập không đổi (ràng buộc số 1).**
   - Không đăng nhập thì app chạy y như trước: không gọi mạng tới máy chủ, không thêm bước bắt buộc,
     luồng dữ liệu local không đổi, không có màn hình hay thông báo nào chặn.
   - Khi chưa đăng nhập, `Runtime.team()` trả `None`, và mọi điểm móc nối đều thoát ngay.
2. **Local-first.**
   - SQLite local vẫn là nguồn chính của client.
   - Dữ liệu lấy từ máy chủ được chép về local, dùng được cả khi offline.
   - Thay đổi schema local chỉ thêm, không phá dữ liệu cũ.
3. **Không chặn, tự lùi về local.** Đã đăng nhập mà máy chủ lỗi hoặc mất mạng:
   - connect timeout 5 s;
   - bộ ngắt mạch: lỗi liên tiếp thì coi như offline 60 s;
   - tải lên qua hàng đợi bền vững `team_outbox`, gửi lại khi có mạng.
4. **Đối tượng bất biến, định danh theo nội dung.**
   - Tài liệu định danh bằng sha256.
   - Số liệu bóc tách là fact set theo `(sha256, extractor_version)`.
   - Báo cáo chỉ rút lại hoặc thay bằng bản mới (`supersedes`), không sửa.
5. **Máy chủ không phân tích PDF.** Nó chỉ lưu file và dữ liệu client đã bóc tách.
6. **Một nguồn hợp đồng.** Package `spinx_contracts` dùng chung cho client và server.
7. **Nội dung của người khác là dữ liệu, không phải lệnh.**
   - Báo cáo nhóm không được đưa vào agent như dữ kiện.
   - Bước kiểm tra số liệu chỉ chấp nhận số có nguồn tài liệu hoặc API.

## 2. Kiến trúc

```
 Desktop A (Tauri)                         VPS (Docker Compose)
 ┌────────────────┐ HTTPS + Bearer token  ┌─────────────────────────────────────┐
 │ Rust: cất token│                       │ nginx của VPS :443 (certbot, giới   │
 │  (Credential   │                       │   hạn body, HSTS) → 127.0.0.1:8740  │
 │   Manager)     │                       │ api: FastAPI spinx_server (uvicorn) │
 │ Python sidecar ──── httpx ───────────▶ │ worker: job nền (nhúng vector, kiểm │
 │  team/ client  │                       │   tra toàn vẹn) — hàng đợi Postgres │
 │  team_outbox   │                       │ db: PostgreSQL + pgvector + unaccent│
 │  SQLite local  │                       │   + citext (chỉ mạng nội bộ Docker) │
 └────────────────┘                       │ blobs: volume /data/blobs/ab/<sha>  │
 Desktop B, C …                           │ backup: pg_dump + restic → offsite  │
                                          └─────────────────────────────────────┘
```

- **Client gọi máy chủ từ Python (httpx).** Python đã làm mọi lời gọi HTTPS ra ngoài và tôn trọng
  `HTTPS_PROXY` / `SSL_CERT_FILE`.
- **Rust không gọi máy chủ:**
  - `reqwest` của Rust build không có TLS, chỉ phục vụ loopback;
  - CSP của webview chặn mọi kết nối ra ngoài.
- Rust chỉ cất token vào Credential Manager. Rust vẫn là bên duy nhất ghi khoá (ADR 0005).
- **Triển khai giống spinxbook** (người dùng quyết định ngày 2026-12-19, thay cho Caddy):
  - Docker chỉ mở API ở `127.0.0.1:${SPINX_SERVER_PORT}` (mặc định 8740);
  - nginx cài sẵn trên VPS lo TLS (certbot) và chuyển request vào cổng đó, theo mẫu
    `server/deploy/nginx-spinx-server.conf`;
  - nginx gửi `X-Forwarded-For $remote_addr`. Máy chủ chỉ tin header này khi
    `SPINX_SERVER_TRUST_PROXY=true` và chỉ lấy phần tử cuối, nên client không giả IP được.

## 3. Luồng nghiệp vụ

### 3.1 Đăng nhập và đăng xuất

```
UI ──team_login{server_url, username, password}──▶ Rust
Rust ──POST /v1/team/login (route nội bộ, không có trong allowlist webview)──▶ Python
Python ──GET {url}/api/v1/meta──▶ máy chủ        (giao thức, min_client_version)
Python ──POST {url}/api/v1/auth/login──▶ máy chủ  → {token "spx_…", expires_at, user}
Python: giữ token trong RAM, ghi [team] enabled/server_url vào settings.toml
Python ──{token, status}──▶ Rust: cất token vào tài khoản team_server_token
Rust ──TeamStatus (không có token)──▶ UI
```

- Mật khẩu chỉ đi qua bộ nhớ, không lưu ở đâu.
- Token dùng được ngay, không phải khởi động lại sidecar.
- Các lần khởi động sau, token tới Python qua dòng bootstrap (trường `secrets` có sẵn).
- **Đăng xuất:** `team_logout` → Python thu hồi token trên máy chủ (`POST /auth/logout`), xoá khỏi
  RAM, đặt `enabled=false` → Rust xoá token khỏi Credential Manager. Dữ liệu đã chép về local được
  giữ lại.
- Khi `SPINX_CREDENTIAL_STORE=off` (E2E), token chỉ sống trong RAM của phiên.
- **URL máy chủ:**
  - chỉ chấp nhận `https://`, riêng `http://localhost`, `127.0.0.1`, `[::1]` được phép cho dev và
    test;
  - luôn kiểm tra chứng chỉ, không có tuỳ chọn bỏ qua.
- Máy chủ trả giao thức khác major, hoặc client cũ hơn `min_client_version`, thì trạng thái là
  "Máy chủ không tương thích" và app chạy local.

### 3.2 BCTC theo mã: local → máy chủ nhóm → nguồn khác → tải lên

```
 mở mã / bắt đầu phân tích
   ├─▶ trả ngay dữ liệu local (best_facts như hiện tại — không đổi)
   └─▶ nếu đã đăng nhập: TeamSync.ensure_ticker(X)   (chạy nền; TTL 10 phút/mã)
         GET /api/v1/tickers/X/documents → sha256, kỳ, loại, extractor_version mới nhất
         với mỗi tài liệu local chưa có, hoặc máy chủ có fact set mới hơn:
           tải meta + fact set + chunk set (+ vector đúng model_id embedding local)
           → ghi SQLite trong 1 transaction, origin='team', contributed_by
           → tải file gốc chạy nền (cần để xem trang/trích dẫn; lỗi thì tải khi mở trang)
         xong → phát sự kiện cho UI làm mới dữ liệu
 không có ở đâu → "Chưa có dữ liệu" + gợi ý nạp file BCTC
 nạp file local thành công + đã đăng nhập + upload_documents bật:
   └─▶ team_outbox: POST /documents/check → PUT file → PUT fact set
       → PUT chunk set (+ vector) → PUT trang OCR
```

- **Nguồn khác** hiện là file người dùng chọn nạp. Sau này có thể thêm `DocumentSourceProvider` tự
  tải từ trang công bố thông tin.
- **Trang OCR** được chia sẻ để máy khác bóc tách lại bằng phiên bản mới mà không phải OCR.
- **Trước khi agent chạy:** có một step "Đồng bộ dữ liệu nhóm", tối đa 10 s. Lỗi thì ghi cảnh báo
  và chạy tiếp bằng dữ liệu local.
- **Nhiều phiên bản fact set:** `extractor_version` cao hơn thắng ở cả hai phía.
  - Local mới hơn thì tải lên.
  - Máy chủ mới hơn thì thay fact của tài liệu đó ở local.
  - Giới hạn (S7): máy chủ từ chối phiên bản lớn hơn `EXTRACTOR_VERSION` mà nó được build cùng
    (`SPINX_SERVER_MAX_EXTRACTOR_VERSION`). Tài liệu người dùng tự nạp chỉ nhận phiên bản mà chính
    app biết. Nếu không có giới hạn này, một phiên bản bịa sẽ thay số liệu trên mọi máy, và không
    bản thật nào thắng lại được.
- **Fact tốt nhất** giữa nhiều tài liệu vẫn được chọn lúc đọc bằng `Database.best_facts`. Máy chủ chỉ
  giữ fact set thô.

### 3.3 Dữ liệu thị trường

Một tầng mới được chèn vào `services/market.py`, giữa bước kiểm tra cache và bước gọi DNSE:

1. Cache local.
2. Nếu đã đăng nhập, hỏi máy chủ phần còn thiếu: `GET /api/v1/market/X/eod?from=&to=`.
3. Phần vẫn thiếu thì gọi DNSE.
4. Các phiên vừa lấy từ DNSE được đưa vào outbox nếu `upload_market` bật và máy chủ cho phép.

Quy tắc:

- Chỉ nhận phiên đã chốt, tức sau 15:30 giờ Việt Nam.
- `ApiSource` gốc giữ nguyên: provider `dnse`, thời điểm lấy, thang đơn vị. Người đóng góp ghi ở cột
  riêng.
- Phiên trùng mà khác giá trị: máy chủ giữ bản đầu và ghi vào `market_conflicts`.
- Khối ngoại làm tương tự. Hồ sơ doanh nghiệp dùng TTL 7 ngày như local.
- Chia sẻ dữ liệu DNSE bật mặc định theo quyết định của người dùng. Máy chủ có công tắc
  `share_market_data` để tắt.

### 3.4 Chia sẻ báo cáo phân tích

- **Chia sẻ thủ công là mặc định:** nút "Chia sẻ lên nhóm" trên báo cáo. Tự động chia sẻ là tuỳ
  chọn `auto_share_reports`, mặc định tắt. UI nói rõ câu hỏi cũng được chia sẻ cùng báo cáo.
- **Trước khi tải báo cáo lên,** outbox đưa lên mọi tài liệu và fact set mà trích dẫn tham chiếu.
  Máy chủ trả 409 kèm danh sách nếu vẫn thiếu, nên người nhận luôn mở được trích dẫn.
- **Tab "Báo cáo nhóm"** chỉ hiện khi đã đăng nhập:
  - danh sách theo mã, gồm tác giả, ngày, model, ✓/⚠ grounding;
  - mở xem chỉ đọc, và lưu cache local với `origin='team'`;
  - trích dẫn tới tài liệu chưa có ở local thì tải từ máy chủ.
- **Rút báo cáo:** tác giả hoặc admin xoá mềm. Muốn sửa thì chia sẻ bản mới có `supersedes`.

### 3.5 RAG

- **Đồng bộ theo mã** (3.2) chép chunk và vector về local, nên `search_documents` dùng được ngay và
  dùng được offline.
- **Tìm toàn kho nhóm:** `POST /api/v1/search`.
  - Hybrid gồm `tsvector` trên văn bản bỏ dấu, giống FTS5 local, và pgvector cosine. Hai kết quả gộp
    bằng RRF k=60, giống `rag/store.py`.
  - Lọc được theo mã, loại tài liệu và kỳ.
- **Vector theo `model_id`:**
  - chỉ so vector cùng model;
  - client gửi kèm vector truy vấn do model embedding local tính;
  - máy chủ chưa có vector của model đó thì chỉ tìm theo từ khoá và báo rõ.
- **Ai tạo vector:** client đóng góp. Worker nhúng phía máy chủ là tuỳ chọn:
  - Voyage, với key đặt trên máy chủ;
  - hoặc Ollama bge-m3 nếu VPS có ít nhất 8 GB RAM.
- **Giai đoạn sau:**
  - `search_documents` có tuỳ chọn tìm cả kho nhóm khi không giới hạn mã (S6 đã làm, tham số
    `scope`);
  - chỉ mục văn bản báo cáo nhóm, gắn nhãn "ý kiến". Số trong đó không được nhận là số đã kiểm
    chứng. (Chưa làm: S6 chỉ cho tìm báo cáo trong giao diện.)

## 4. Mô hình dữ liệu máy chủ (PostgreSQL)

- **Extension:** `vector` (pgvector ≥ 0.8.2, bản đã vá CVE-2026-3172), `unaccent`, `citext`.
- **Kiểu dữ liệu tiền:** `NUMERIC`. API trả về `DecimalStr`.
- **Tìm toàn văn:** hàm `f_unaccent` khai báo `IMMUTABLE` để dùng được trong cột sinh `tsv`, với cấu
  hình `simple`.

| Bảng | Cột chính | Ghi chú |
|---|---|---|
| `users` | id uuid, username citext uniq, display_name, password_hash (Argon2id), role `admin\|member\|reader`, disabled_at | admin tạo bằng CLI |
| `device_tokens` | id, user_id, token_hash bytea uniq (SHA-256), device_name, created_at, last_used_at, expires_at (90 ngày trượt), revoked_at | thu hồi từng máy |
| `login_attempts` | username, ip, at, ok | chống dò mật khẩu, dùng chung giữa các worker uvicorn |
| `audit_log` | at, user_id, action, object_type, object_id, ip, detail jsonb | ghi mọi thao tác ghi |
| `documents` | sha256 PK, ticker, doc_type, period, scope, audit_status, regime, file_name, mime, size, page_count, meta jsonb, blob_key, uploaded_by, uploaded_at, withdrawn_at | file nằm ở blob store |
| `document_pages` | (sha256, page, engine) PK, quality, ocr jsonb (hộp chữ) | chia sẻ cache OCR |
| `fact_sets` | id, document_sha256, extractor_version, payload_sha256, counts, warnings, uploaded_by, uploaded_at; UNIQUE(sha256, extractor_version) | cùng version mà khác nội dung: ghi nhận, giữ bản đầu |
| `facts` | (fact_set_id, fact_id) PK, ticker, period, statement_type, scope, canonical_code, status, restated, value numeric NULL, fact jsonb | index (ticker, scope, canonical_code, period) |
| `chunk_sets` | id, document_sha256 UNIQUE, chunker_version, params jsonb | mỗi tài liệu một bộ chunk, version mới thay version cũ |
| `chunks` | (chunk_set_id, seq) PK, document_sha256, ticker, page, printed_page, heading, text, `tsv` (cột sinh) | GIN index |
| `chunk_vectors` | (chunk_set_id, seq, model_id) PK, dim, embedding `vector` | HNSW theo từng model (xem bên dưới) |
| `price_bars`, `foreign_trading` | (ticker, date, provider) PK, cột số chính, row jsonb, fetched_at, contributed_by | |
| `company_profiles` | ticker PK, profile jsonb, fetched_at | |
| `market_conflicts` | dataset, ticker, date, existing, incoming, contributed_by, at | admin xem |
| `reports` | id `rpt_…` PK, ticker, title, author_id, created_at, shared_at, provider, model, grounding_passed, report jsonb, supersedes_id, withdrawn_at, tsv | |
| `report_documents` | report_id, document_sha256 | bảo đảm trích dẫn mở được |
| `jobs` | kind, payload, status, attempts, run_after, locked_at | worker dùng `FOR UPDATE SKIP LOCKED`, không cần Redis |

- **Index vector:** dùng index biểu thức `(embedding::vector(1024))` kèm `WHERE model_id = …`. Nhờ vậy
  nhiều model với số chiều khác nhau cùng tồn tại được. Dùng `halfvec` thì dung lượng giảm một nửa.
- **Blob store:**
  - interface `BlobStore`, bản đầu là `LocalFsBlobStore` (`/data/blobs/ab/<sha256>`);
  - file được ghi ra file tạm, kiểm lại sha256, rồi mới đổi tên;
  - S3/MinIO để sau.

## 5. API máy chủ

Mọi endpoint nằm dưới `/api/v1` và nhận header `X-Spinx-Team-Protocol: 1`. Mọi endpoint, trừ `/meta`
và `/auth/login`, cần `Authorization: Bearer spx_…`.

| Nhóm | Endpoint |
|---|---|
| Chung | `GET /meta`: phiên bản, giao thức, `min_client_version`, tính năng (`share_market_data`, các model vector có sẵn, search), giới hạn kích thước |
| Auth | `POST /auth/login` {username, password, device_name} → {token, expires_at, user} · `POST /auth/logout` · `GET /me` |
| Tài liệu | `POST /documents/check` {sha256[]} → những tài liệu đã có · `PUT /documents/{sha}` (body là file, idempotent) · `GET /documents/{sha}` · `GET /documents/{sha}/file` (hỗ trợ Range) · `GET /tickers/{t}/documents` |
| Số liệu | `PUT /documents/{sha}/fact-sets/{extractor_version}` · `GET /documents/{sha}/fact-sets/latest` |
| RAG | `PUT /documents/{sha}/chunks` · `GET /documents/{sha}/chunks?model_id=` (kèm vector nếu có) · `PUT /documents/{sha}/pages` · `POST /search` {query, query_vector?, model_id?, tickers?, doc_types?, periods?, k} |
| Thị trường | `GET\|POST /market/{t}/eod` · `GET\|POST /market/{t}/foreign` · `GET\|PUT /market/{t}/profile`. Phản hồi kèm các khoảng ngày đã có |
| Báo cáo | `GET /reports?ticker=&author=&since=&q=` · `GET /reports/{id}` · `POST /reports` (idempotent theo id + tác giả) · `DELETE /reports/{id}` (xoá mềm) |

**Kiểm tra dữ liệu tải lên:**

- Mọi body được kiểm bằng hợp đồng Pydantic (`extra="forbid"`).
- File:
  - sha256 phải khớp;
  - tối đa 300 MB, bằng giới hạn local;
  - magic bytes phải là `%PDF` hoặc ZIP (xlsx/xlsm).
- Fact phải có `DocumentSource.document_id` bằng đúng sha256 của tài liệu.
- Số trang của chunk không được vượt `page_count`.
- Báo cáo không được trích dẫn tài liệu máy chủ chưa có. Nếu có, trả 409 kèm danh sách.

**Quyền:**

| Role | Quyền |
|---|---|
| `reader` | chỉ đọc |
| `member` | đọc, tải lên, chia sẻ, rút nội dung của chính mình |
| `admin` | như `member`, thêm quyền rút nội dung của người khác |

Quản lý người dùng chỉ làm qua CLI trên VPS, không có trang admin trên web.

## 6. Bảo mật (VPS mở Internet)

- **Mạng:**
  - ra Internet chỉ có nginx của VPS (80/443);
  - api chỉ mở cổng ở `127.0.0.1`; Postgres nằm trong mạng nội bộ Docker, không có đường ra vào;
  - tường lửa ufw chỉ mở 22/80/443;
  - SSH chỉ dùng khoá;
  - bật cập nhật bảo mật tự động.
- **HTTPS:** chứng chỉ Let's Encrypt qua certbot, HSTS. Tắt `/docs` và `/openapi.json`; mẫu nginx
  chỉ chuyển `/api/`.
- **Đăng nhập:**
  - mật khẩu băm Argon2id;
  - giới hạn số lần sai theo username và theo IP (ví dụ 5 lần / 15 phút), có trễ tăng dần;
  - thông báo lỗi chung chung;
  - token lưu dạng hash, hết hạn trượt 90 ngày, thu hồi được;
  - không tự đăng ký tài khoản.
- **Upload:**
  - giới hạn body ở cả nginx lẫn app: 300 MB cho file gốc, 64 MB cho dữ liệu một tài liệu
    (fact set, chunk, vector, trang OCR), 5 MB cho route khác;
  - kiểm magic bytes, không bao giờ mở file ra phân tích hay chạy;
  - trả file với `Content-Disposition: attachment` và `X-Content-Type-Options: nosniff`.
- **DB:**
  - app dùng role không phải superuser;
  - migration (Alembic) chạy bằng role riêng;
  - mọi truy vấn có tham số (SQLAlchemy Core).
- **Riêng tư:** không bao giờ tải lên API key, `settings.toml`, đường dẫn tuyệt đối hay log.
- **Sao lưu:**
  - `pg_dump` hằng ngày;
  - blob đẩy offsite bằng restic, giữ 30 ngày;
  - có quy trình khôi phục thử hằng tháng: [team-server-deploy.md](team-server-deploy.md), mục 10–11.

## 7. Thay đổi phía client

### Cấu hình `[team]` (`config.py`)

| Trường | Mặc định | Ý nghĩa |
|---|---|---|
| `enabled` | `false` | do đăng nhập/đăng xuất đặt |
| `server_url` | — | `https://…` |
| `upload_documents` | `true` | tự tải tài liệu, fact set, chunk và trang OCR lên sau khi nạp |
| `upload_market` | `true` | tải lên các phiên giá/khối ngoại lấy từ DNSE |
| `auto_share_reports` | `false` | tự chia sẻ báo cáo mới |
| `sync_ttl_min` | `10` | khoảng tối thiểu giữa hai lần hỏi máy chủ về cùng một mã |
| `connect_timeout_s` / `request_timeout_s` | `5` / `20` | |
| `max_download_mb` | `300` | giới hạn tải file gốc |

Tài khoản Credential Manager mới là `team_server_token`. Nó có tên khác mục `[team]` để biến môi
trường `SPINX_*` không trùng với pydantic-settings.

### Python (`spinx_backend/`)

- Package `team/`:
  - `client.py`: `TeamClient`, gồm httpx, bộ ngắt mạch và header giao thức. Mọi lỗi được gói thành
    `TeamUnavailable` để caller bỏ qua.
  - `session.py`: login, logout, status.
  - `sync.py`: `ensure_ticker` và nhập tài liệu, fact set, chunk, vector.
  - `outbox.py`: worker asyncio, chỉ khởi động khi đã đăng nhập.
  - `market_bridge.py`, `reports.py`.
- `runtime.py`: `team() -> TeamClient | None`.
- `api/team.py`:
  - cho webview: `/v1/team/status`, `/v1/team/sync/{ticker}`, `/v1/team/reports[/{id}]`,
    `/v1/team/reports/{id}/share`, `/v1/team/documents/{sha}/fetch`, `/v1/team/outbox`;
  - chỉ Rust gọi: `/v1/team/login`, `/v1/team/logout`.
- Các điểm móc nối. Mỗi chỗ mở đầu bằng `if team is None: return`.
  - `services/market.py`: tầng máy chủ.
  - `tasks/ingest.py`: đưa vào outbox sau khi nạp xong.
  - `tasks/analysis.py`: step đồng bộ trước khi chạy agent.
- `storage/db.py`, chỉ thêm, không sửa:
  - khung migration bằng `PRAGMA user_version` (đã có từ S1: `_MIGRATIONS`, bước v2 dựng lại chỉ
    mục từ khoá);
  - cột `origin` (`local`/`team`), `contributed_by`, `remote_synced_at` cho `documents` và `reports`;
  - bảng `team_outbox` (kind, object_key, status, attempts, next_attempt_at, last_error);
  - bảng `team_sync_state` (ticker, kind, last_checked_at);
  - hàm nhập dữ liệu nhóm.
- Hợp đồng (chỉ thêm trường tuỳ chọn, báo cáo cũ vẫn đọc được). Phần này đã làm ở S1:
  - `DocumentMeta.extractor_version` (số nguyên), cùng hằng `EXTRACTOR_VERSION` trong
    `spinx_backend/documents/__init__.py`. Hằng này tăng mỗi khi kết quả bóc tách đổi;
    `tests/test_extractor_version.py` giữ bằng fingerprint kết quả trên tài liệu tổng hợp.
  - `Report` thêm:
    - câu hỏi: `question`;
    - model và chi phí: `answered_models` (các model thực trả lời, khác `model` khi có fallback),
      `effort`, `usage`;
    - mốc dữ liệu: `data_as_of` (phiên giá cuối trong cache, kỳ BCTC mới nhất),
      `scope_document_ids`, `embedding_model_id`;
    - nguồn gốc: `app_version`, `author` (máy chủ điền khi chia sẻ).
  - `Citation` thêm `label`, `display`, `quantities`, `fact_ids`, để người nhận xem và kiểm lại được.
- S3 thêm module `spinx_contracts/team.py`: `TeamStatus`, `TeamServerInfo`, payload tải lên/tải về,
  `chunk_set_digest`. S6 thêm `TeamSearchRequest` / `TeamSearchHit` / `TeamSearchResult`.

### Rust (`src-tauri/src/`)

- `secrets.rs`: thêm tài khoản `team_server_token`.
- `commands/team.rs`: `team_login`, `team_logout`. Hai lệnh gọi route nội bộ của sidecar rồi cất hoặc
  xoá token, và không bao giờ trả token cho webview.
- `api_routes.rs`: thêm các route `/v1/team/*` dành cho webview, trừ login/logout. Kèm test.

### UI (`frontend-rust/src/`)

- **Cài đặt:** thẻ "Máy chủ nhóm".
  - Chưa đăng nhập: URL, tài khoản, mật khẩu, nút Đăng nhập.
  - Đã đăng nhập: người dùng, trạng thái, số mục chờ tải lên, các công tắc upload, nút Đăng xuất.
  - `SECRET_INFO` không hiện `team_server_token` như một ô dán key.
- **Thanh trên:** badge "Nhóm", chỉ hiện khi đã đăng nhập.
- **Tài liệu:** cột Nguồn ("Máy này" / "Nhóm · tên người đóng góp") và trạng thái "chưa tải bản
  gốc".
- **Phân tích:** nút "Chia sẻ lên nhóm", tab "Báo cáo nhóm", nhãn tác giả trên báo cáo nhóm.

### Đã làm ở S3, và chỗ khác thiết kế ở trên

- **Package `team/`** chia khác bản thiết kế:

  | File | Việc |
  |---|---|
  | `client.py` | `TeamClient` (httpx, header giao thức, bộ ngắt mạch 2 lỗi → nghỉ 60 s). Lỗi tách thành `TeamUnavailableError`, `TeamAuthError`, `TeamIncompatibleError`, `TeamRejectedError` để caller xử lý đúng từng loại |
  | `service.py` | `TeamService`: phiên, trạng thái, worker outbox; hàm `login` / `logout` |
  | `store.py` | bảng `team_outbox`, `team_sync_state` |
  | `sync.py` | `ensure_ticker`, tải file gốc |
  | `uploads.py` | outbox: tải tài liệu, fact set, chỉ mục, trang OCR lên |

  `Runtime.team()` trả `TeamService | None`. `None` khi chưa đăng nhập: không request, không task
  nền, không ghi bảng nhóm (`tests/test_team.py` giữ bất biến này).
- **Route cho webview ở S3:**
  - `GET /v1/team/status`, `PUT /v1/team/preferences`;
  - `POST /v1/team/sync/{ticker}`;
  - `POST /v1/team/outbox/backfill` (xếp tài liệu đã có vào hàng đợi), `POST /v1/team/outbox/retry`;
  - `POST /v1/team/documents/{id}/fetch`.

  Báo cáo để S5.
- **`[team]` không nằm trong `EDITABLE_SECTIONS`.** Đăng nhập/đăng xuất đặt `enabled` và
  `server_url`; `/v1/team/preferences` đổi `upload_documents` (từ S4 cả `upload_market`).
  `auto_share_reports` để S5.
- **File gốc chỉ tải khi cần**, không tải nền ngay sau đồng bộ. Hai đường:
  - nút "tải về" ở màn Tài liệu;
  - tự tải khi mở trang trích dẫn của tài liệu nhóm. Lệnh `document_page` của Rust vì thế chờ
    tới 120 s.
- **Chunk chép về không tự tạo vector.** Có vector máy chủ cùng model embedding thì dùng luôn. Không
  có thì tìm theo từ khoá, cho tới khi người dùng bấm "Tạo lại chỉ mục" (cần file gốc).
- **Vector chỉ được nhận khi khớp bộ chunk:** client gửi `chunk_set_sha256` (`chunk_set_digest`),
  máy chủ từ chối 409 nếu khác bộ đang lưu hoặc khác `chunker_version`.
- **Fact set** của tài liệu nạp trước khi có `extractor_version` không được tải lên, vì máy khác
  không so được phiên bản. File gốc, chỉ mục và trang OCR vẫn lên.
- **Tài liệu nhóm không bao giờ được tải lên lại.** Fact set mới hơn trên máy chủ thay số liệu ở
  local nhưng giữ chỉ mục.
- **Phân tích:** step `sync` "Đồng bộ dữ liệu nhóm" chạy trước agent, tối đa 10 s. Lỗi thì ghi
  trạng thái lỗi cho step đó rồi chạy tiếp bằng dữ liệu local.
- **Rust:** token nằm ở tài khoản Credential Manager `team_server_token`. Tài khoản này không thuộc
  `SecretAccount`, nên màn API key không bao giờ thấy nó. Với `SPINX_CREDENTIAL_STORE=off` token chỉ
  sống trong RAM của phiên. Nếu lưu token thất bại, `team_login` thu hồi nó ngay trên máy chủ.
- **UI:** cột Nguồn chỉ hiện khi đã đăng nhập hoặc có tài liệu nhóm, nên người dùng độc lập thấy
  màn hình như cũ. Dưới tên doanh nghiệp có một dòng "Dữ liệu nhóm: chép về N tài liệu" khi đồng
  bộ mang về gì đó.
- **Đã thử bằng tay (2026-12-19):** máy chủ chạy local, hai sidecar, giao diện trình duyệt.
  - Máy B mở mã ABC thì chép về tài liệu của máy A, có ngay chỉ số.
  - Tải file gốc chạy được.
  - Máy chủ tắt thì badge chuyển "Mất kết nối"; đăng xuất vẫn được.
  - Đã đăng xuất thì không còn badge và cột Nguồn.
- **Smoke test Docker** (`server/deploy/smoke_test.py`) chạy lại sau S3, đạt hết (2026-12-19).

### Đã làm ở S4, và chỗ khác thiết kế ở trên

- **API máy chủ** (`api/market.py`):

  | Endpoint | Việc |
  |---|---|
  | `GET /market/{t}/eod?provider=&start=&end=` | các phiên đã có, theo ngày. Tối đa 3.700 ngày một lần đọc |
  | `POST /market/{t}/eod` `{bars}` | tối đa 5.000 phiên; trả `accepted`, `unchanged`, `conflicts`, `skipped` |
  | `GET` / `POST /market/{t}/foreign` | như trên, body `{days}` |
  | `GET` / `PUT /market/{t}/profile` | `{profile, fetched_at}`; 404 khi chưa có |

  Tham số là `start`/`end` (không phải `from`/`to` như bản thiết kế), cùng tên với API của sidecar.
  Phản hồi **không** kèm "các khoảng ngày đã có": client dùng lại đúng quy tắc "đủ chưa" của cache
  local (thiếu quá 15% số ngày giao dịch, hoặc phiên cuối cũ hơn 4 ngày), nên máy chủ không phải
  ghi lại khoảng ngày mỗi lần tải lên.
- **Khoá phiên là `(ticker, provider, date)`**; `provider` lấy từ `ApiSource` của phiên. Mỗi phiên
  phải có đúng một nhà cung cấp làm nguồn. Client luôn hỏi theo nhà cung cấp của chính nó (`dnse`),
  nên giá từ hai nguồn khác nhau (có thể một nguồn đã điều chỉnh, một nguồn chưa) không bao giờ bị
  trộn.
- **Phiên trùng:** so các giá trị số (open/high/low/close/volume…, khối ngoại: mua/bán/ròng/room),
  không so thời điểm lấy trong nguồn và không phân biệt `25000` với `25000.00`.
  - Giống nhau: `unchanged`, không ghi nhật ký audit.
  - Khác nhau: giữ bản đầu, ghi `market_conflicts` (bản đang lưu, bản gửi lên, người gửi). Cùng một
    giá trị khác chỉ ghi một lần.
  - Xem bằng `spinx-admin market-conflicts`. Nếu DNSE điều chỉnh lại lịch sử giá (hiện DNSE không
    nói giá có điều chỉnh hay không, `adjusted = null`), bảng này sẽ đầy lên; khi đó admin chạy
    `spinx-admin market-purge MÃ --yes` để thành viên kế tiếp nạp lại từ DNSE.
- **Phiên chưa chốt** (trước 15:30 giờ Việt Nam) bị bỏ qua và đếm vào `skipped`, không làm hỏng cả
  request; client và máy chủ dùng chung `spinx_contracts.market.last_final_session`. Hàm này dùng
  múi giờ cố định UTC+7 thay cho `ZoneInfo`, vì image `python:3.13-slim` không có tz database.
- **Hồ sơ doanh nghiệp:** bản lấy gần nhất thắng (hồ sơ thay đổi theo thời gian, khác phiên giá).
  `fetched_at` phải có múi giờ và không được ở tương lai quá 5 phút.
- **Quyền:** ai đăng nhập cũng đọc được; chỉ `member`/`admin` tải lên. Khi
  `SPINX_SERVER_SHARE_MARKET_DATA=false`, mọi route thị trường trả 403.
- **Client:**
  - `services/market.py` nhận thêm một `MarketBridge` (Protocol). `Runtime.market()` truyền
    `team.market` khi đã đăng nhập, `None` khi chưa. Với `None`, mọi nhánh giữ nguyên như trước;
    test bất biến trong `tests/test_team.py` gọi cả giá, khối ngoại, hồ sơ và watchlist khi chưa
    đăng nhập.
  - Thứ tự: cache local → máy chủ (chỉ phần cache thiếu) → DNSE (phần còn thiếu) → xếp vào outbox.
    Dữ liệu từ máy chủ chỉ điền ngày local chưa có (`add_missing_prices`), không đè dữ liệu máy này
    tự lấy.
  - `refresh=true` nghĩa là "lấy từ DNSE", nên bỏ qua máy chủ. Riêng khi chưa có key DNSE, máy chủ
    là nguồn duy nhất nên vẫn được hỏi.
  - **Chưa có key DNSE mà đã đăng nhập:** trả những gì cache và máy chủ có, kể cả khi chưa đủ, thay
    vì báo lỗi. Không có gì ở đâu cả thì vẫn báo lỗi "chưa có key" như cũ. `MarketStatus` có thêm
    `team`; giao diện dùng `configured || team` để hiện giá, khối ngoại và hồ sơ.
  - Outbox thêm loại `eod`, `foreign` (object `MÃ:từ:đến`) và `profile`. Lúc gửi, client đọc lại
    cache local trong khoảng đó, gửi mỗi lần 1.000 phiên.
  - Không xếp hàng khi: tắt `upload_market`, tài khoản `reader`, hoặc máy chủ đã tắt chia sẻ. Máy
    chủ trả 403 thì bỏ mục đó; nếu không phải do tài khoản chỉ đọc thì coi như máy chủ đã tắt và bỏ
    cả hàng đợi thị trường.
  - Tắt `upload_market` cũng bỏ các mục thị trường đang chờ, vì lấy lại rẻ và người khác cũng đóng
    góp được. Tài liệu đang chờ thì vẫn giữ như S3.
  - Worker chỉ hẹn giờ theo các loại mục đang được phép gửi. Trước đây, khi tắt upload mà còn mục
    chờ, worker thức dậy mỗi giây.
  - `TeamService.refresh` đọc lại `/meta` mỗi lần kiểm tra (tối đa mỗi phút khi giao diện đang mở),
    nên thấy được admin bật/tắt công tắc mà không cần đăng nhập lại.
- **Hợp đồng:**
  - `spinx_contracts/team.py`: `MarketBarsUpload`/`Download`, `ForeignUpload`/`Download`,
    `ProfileUpload`/`Download`, `MarketUploadResult`.
  - `TeamStatus` thêm `upload_market`, `market_shared`.
  - `TeamPreferences` thành cập nhật từng phần: trường bỏ trống thì giữ nguyên.
- **UI:** thẻ "Máy chủ nhóm" có công tắc thứ hai "Tự chia sẻ lên nhóm giá, khối ngoại và hồ sơ
  doanh nghiệp…". Máy chủ đã tắt chia sẻ thì công tắc bị khoá, kèm một dòng giải thích. Watchlist
  hiện thông báo khi giá đang lấy từ máy chủ nhóm.
- **Đã thử bằng tay (2026-12-20):**
  - Chạy máy chủ local và một sidecar không có key DNSE, đăng nhập bằng tài khoản `member`.
  - Mở HPG thì có tên và sàn, giá đóng cửa phiên gần nhất, biểu đồ giá và biểu đồ khối ngoại, tất cả
    lấy từ phần thành viên khác đã tải lên.
  - Bật/tắt công tắc thị trường thì giá trị được ghi đúng vào `settings.toml`.
- **Smoke test Docker** chạy lại sau S4, đạt hết (2026-12-20). Có thêm bước thị trường chạy trong
  image thật: lưu một phiên giá, bỏ qua phiên chưa chốt, ghi xung đột khi gửi lại giá khác, đọc lại
  hồ sơ, `spinx-admin market-conflicts`, nhật ký audit `market.*`. Route thị trường đi qua
  `location /api/` của mẫu nginx, giới hạn body 5 MB; client gửi mỗi lần 1.000 phiên, khoảng
  0,5 MB.

### Đã làm ở S5, và chỗ khác thiết kế ở trên

- **API máy chủ** (`api/reports.py`, migration `0004_reports`: bảng `reports`, `report_documents`):

  | Endpoint | Việc |
  |---|---|
  | `GET /reports?ticker=&author=&since=&limit=` | mới chia sẻ trước; `since` phải có múi giờ (thiếu thì 422); `limit` 1–500, mặc định 200; không có báo cáo đã rút |
  | `GET /reports/{id}` | `{report, shared_at}`, `report.author` lấy từ bảng `users`; đã rút thì 404 |
  | `POST /reports` `{report}` | `member`/`admin`; 201 khi lưu, 200 `created=false` khi đã có |
  | `DELETE /reports/{id}` | 204; chỉ tác giả hoặc admin (không thì 403); gọi lại vẫn 204 |

  - Mã báo cáo phải đúng `rpt_` + 16 ký tự hex (`REPORT_ID_PATTERN`). Máy chủ bỏ `author` client
    gửi lên và gắn tài khoản đang đăng nhập.
  - Mọi tài liệu mà trích dẫn `DocumentSource` trỏ tới phải có trên máy chủ và chưa bị rút. Không
    thì trả 409 `DATA_MISSING`, `detail` liệt kê sha256 còn thiếu (tối đa 10). Mỗi báo cáo trích
    dẫn tối đa `MAX_REPORT_DOCUMENTS` tài liệu.
  - Báo cáo bất biến. Mã báo cáo thuộc về tác giả: tài khoản khác gửi cùng mã thì 409. Tác giả gửi
    lại báo cáo mình đã rút thì báo cáo hiện lại (giữ nội dung cũ, `shared_at` mới). Admin đã rút
    thì không chia sẻ lại được (403).
  - Nhật ký audit: `report.share` và `report.withdraw` (`detail.by_author` cho biết ai rút).
    `spinx-admin stats` thêm dòng "báo cáo nhóm: N (M đã rút)".
- **Khác bản thiết kế:**
  - Không có `supersedes`. Muốn sửa thì chạy phân tích mới; báo cáo mới có mã mới.
  - Không có tham số `q` và cột `tsv` trong `reports` (S6 đã thêm).
  - Hàng đợi tải lên vẫn gửi tài liệu trước báo cáo, nhưng trong cùng một mục: mục `report` tự tải
    các tài liệu LOCAL còn thiếu (`upload_document`), kể cả khi tắt `upload_documents`, vì chia sẻ
    báo cáo đã là lựa chọn của người dùng. Tài liệu còn thiếu mà máy này cũng không có (đã xoá) thì
    mục báo cáo lỗi, kèm lý do.
- **Client:**
  - SQLite migration v4: bảng `team_report_shares(server_url, report_id, shared_at)` ghi báo cáo nào
    đã lên máy chủ nào. Xoá báo cáo local xoá luôn dòng này và mục đang chờ, nhưng **không** rút báo
    cáo khỏi máy chủ; giao diện nói rõ điều này khi hỏi xác nhận xoá.
  - Route sidecar (Rust cho webview gọi, có test allowlist):

    | Route | Việc |
    |---|---|
    | `GET /v1/team/reports?ticker=` | danh sách của nhóm; chưa đăng nhập thì `state=off`, rỗng |
    | `GET /v1/team/reports/{id}` | mở một báo cáo nhóm |
    | `GET` / `POST` / `DELETE /v1/team/reports/{id}/share` | trạng thái (`not_shared`, `queued`, `shared`, `failed`), chia sẻ, rút/huỷ |

  - Chia sẻ: xếp mục `report` vào outbox rồi đánh thức worker. Bản sao báo cáo nhóm thì 409, tài
    khoản `reader` thì 403. Rút: đang chờ thì chỉ huỷ mục; đã lên thì gọi `DELETE` (404 coi như đã
    rút).
  - `auto_share_reports` (mặc định tắt): mỗi báo cáo mới lưu xong thì tự xếp vào hàng đợi. Công tắc
    thứ ba trong thẻ "Máy chủ nhóm", khoá với tài khoản chỉ đọc.
  - **Bản sao báo cáo nhóm** (`origin = team`): mở báo cáo nhóm thì lưu lại để đọc offline. Bản sao
    không bao giờ đè báo cáo LOCAL cùng mã, không có trong danh sách báo cáo của máy này, watchlist
    hay agent.
  - Mở báo cáo nhóm thì `sync.ensure_documents` chép về các tài liệu trích dẫn mà máy này chưa có,
    để mở được trang trích dẫn; file gốc tải khi mở trang. Tài liệu chưa có fact set hay chunk trên
    máy chủ vẫn được chép (`bare`), chỉ có meta.
  - `_import` ghi `extractor_version` theo fact set đã chép về; chép riêng meta thì để trống, để
    lần kiểm tra mã sau vẫn thấy máy chủ có số liệu mới hơn và lấy về.
  - Máy chủ đã rút báo cáo: mở ra thì 404 và bản sao bị xoá. Danh sách đọc được trọn (ít hơn
    `MAX_REPORT_LIST` dòng) thì các bản sao không còn trong danh sách cũng bị xoá, để danh sách
    offline không hiện lại báo cáo đã rút.
  - Offline: danh sách là các bản sao đã mở (`shared_at` trống), kèm dòng "Đang hiện các báo cáo
    nhóm đã mở trên máy này."; mở báo cáo chưa từng mở thì 503.
- **UI:**
  - Màn Phân tích: khi đã đăng nhập, danh sách báo cáo có nút chuyển "Của tôi | Nhóm". Báo cáo nhóm
    hiện tác giả, ngày chia sẻ, model và ✓/⚠ đối chiếu.
  - Báo cáo của máy này có thanh chia sẻ: "Chia sẻ lên nhóm" (kèm lời nhắc câu hỏi và tài liệu
    trích dẫn cũng được chia sẻ), "Đang chờ tải lên…" + "Huỷ", "✓ Đã chia sẻ lúc …" + "Rút khỏi
    nhóm", hoặc lỗi + "Thử lại". Badge nhóm cập nhật theo.
  - Báo cáo nhóm: "Chia sẻ bởi …", ghi chú chỉ đọc, câu hỏi gốc, không có nút xoá; tác giả hoặc
    admin có "Rút khỏi nhóm" (hỏi xác nhận).
- **Bất biến chạy độc lập:** test trong `tests/test_team.py` kiểm khi chưa đăng nhập: báo cáo vẫn
  liệt kê và xoá được, `/v1/team/reports` trả `off`, route chia sẻ trả 409, không có request nào ra
  ngoài, `team_report_shares` rỗng.
- **Đã thử bằng tay (2026-12-20):** máy chủ local, hai sidecar với data dir riêng (Alice, Bob), hai
  giao diện Vite.
  - A chia sẻ báo cáo HPG trích dẫn trang 1 của một PDF chỉ A có. Trạng thái chuyển từ "đang chờ"
    sang "đã chia sẻ".
  - B thấy báo cáo trong tab Nhóm, mở ra có tác giả và câu hỏi. Bấm trích dẫn thì thấy trang 1 của
    PDF tải từ máy chủ. Tab "Của tôi" của B vẫn trống.
  - A rút báo cáo: thanh chia sẻ trở về "Chia sẻ lên nhóm", danh sách nhóm của B trống.
- **Smoke test Docker chưa chạy lại sau S5** (cần build lại image). `smoke_test.py` đã có bước báo
  cáo: 409 khi trích dẫn tài liệu không có, chia sẻ, đọc lại kèm tác giả, rút rồi 404, `stats` đếm
  báo cáo đã rút, audit `report.share`/`report.withdraw`.

### Đã làm ở S6, và chỗ khác thiết kế ở trên

- **Văn bản bỏ dấu dùng chung:** `spinx_contracts.text` (`fold`, `search_words`,
  `chunk_search_text`) và `spinx_contracts.embedding` (tên model, văn bản đem nhúng). App và máy chủ
  gọi cùng một hàm, nên "Nợ vay", "NO VAY" và văn bản OCR mất dấu "No vay" khớp nhau ở cả hai phía.
- **Migration `0005_search`:**
  - cột `folded` (văn bản đã bỏ dấu, Python tính);
  - cột `tsv`: `to_tsvector('simple', folded)`, generated STORED. PostgreSQL 18 mặc định cột
    generated là ảo và không đánh index được, nên phải ghi rõ STORED;
  - index GIN `ix_chunks_tsv` / `ix_reports_tsv`;
  - các dòng có sẵn được bỏ dấu ngay trong migration (chunk theo lô 2000, báo cáo đọc lại từ JSON).
- **`POST /search`** `{query, model_id?, query_vector?, tickers?, doc_types?, periods?, k ≤ 30}`
  trả `{hits, vector_model, notes}`. Mỗi hit có tài liệu, trang, đoạn văn, `matched_by`
  (`keyword` / `vector`) và người tải lên.
  - Từ khoá: các từ nối bằng OR, xếp theo `ts_rank`.
  - Vector: chỉ so vector cùng `model_id`, ép về `vector(dim)` của model đó, cosine. Trong
    transaction có `SET LOCAL hnsw.iterative_scan = relaxed_order` (lọc theo mã/kỳ vẫn đủ kết quả) và
    `plan_cache_mode = force_custom_plan` (để dùng được index riêng của model).
  - Gộp hai danh sách bằng RRF k=60, như `rag/store.py`. Tài liệu đã rút không bao giờ được trả về.
  - Chọn vector truy vấn theo thứ tự:
    1. vector client gửi, nếu máy chủ có vector của model đó;
    2. không thì máy chủ tự nhúng câu hỏi bằng model của mình, nếu có cấu hình;
    3. không nữa thì chỉ tìm theo từ khoá, và `notes` nói rõ lý do.
  - Vector sai số chiều, hoặc `model_id` thiếu `query_vector` (hay ngược lại): 422.
- **`GET /reports?q=`** (tối đa 200 ký tự): báo cáo phải chứa mọi từ của `q` (AND) trong tiêu đề,
  câu hỏi và ba phần nội dung; xếp theo độ khớp trước, rồi mới chia sẻ trước. `q` không có từ nào
  tìm được (chỉ dấu câu) thì bỏ qua.
- **Model nhúng phía máy chủ (tuỳ chọn, mặc định tắt):** `SPINX_SERVER_EMBED_PROVIDER` =
  `none | voyage | ollama`, kèm `_EMBED_MODEL`, `_EMBED_DIM`, `_VOYAGE_API_KEY`, `_OLLAMA_URL`.
  - Tên model giống hệt app (`api:voyage/voyage-4@1024`, `local:ollama/bge-m3`). Nhờ vậy vector máy
    chủ tạo và vector thành viên tải lên dùng chung được.
  - api dùng model này để nhúng câu tìm kiếm. `/meta` báo `features.search`, `embedding_model` và
    `vector_models` (các model máy chủ đang có vector).
  - **`spinx-worker`** (service `worker` trong compose, chỉ chạy với `--profile embed`): tìm bộ chunk
    chưa đủ vector của model máy chủ, nhúng theo lô, ghi `ON CONFLICT DO NOTHING`. Vector thành viên
    đã tải lên được giữ nguyên.
    - Advisory lock: chỉ một worker chạy.
    - Lỗi tạm (429, mạng) thì lùi dần tới 600 giây. Bộ đã có vector cùng tên model nhưng khác số
      chiều thì bỏ qua, không trộn.
    - Voyage tính tiền theo key đặt trên máy chủ.
- **`spinx-admin vector-index [model_id] [--drop]`:** không tham số thì liệt kê các model (số chiều,
  số vector, đã có index chưa). Có tham số thì tạo (hoặc xoá) index HNSW riêng cho model đó:
  `CREATE INDEX CONCURRENTLY … USING hnsw ((embedding::vector(D)) vector_cosine_ops) WHERE
  model_id = '…'`. Tối đa 2000 chiều. Cần role owner:
  `docker compose run --rm migrate spinx-admin vector-index …`. Có ghi audit.
- **Client:**
  - `TeamService.features` giữ phần `features` của `/meta`.
  - `team/search.py`:
    - chỉ gửi vector truy vấn khi model nhúng local nằm trong `vector_models` của máy chủ;
    - chép về máy tài liệu của các hit (`ensure_documents`, như khi mở báo cáo nhóm) để trích dẫn
      mở được. Chờ tối đa 8 giây; quá thì việc chép chạy tiếp ở nền (`TeamService.spawn`, huỷ khi
      đăng xuất).
  - **Công cụ agent:** khi đã đăng nhập, `search_documents` có thêm tham số `scope` (`local` mặc
    định, hoặc `team`).
    - `team` tìm toàn kho nhóm. Chỉ lọc theo mã khi agent ghi rõ `ticker`, không lấy mã của phiên
      phân tích.
    - Máy chủ không trả lời thì tìm trong tài liệu trên máy này, kèm ghi chú.
    - Hit được trích dẫn như đoạn văn tài liệu thường (`DocumentSource`).
    - Chưa đăng nhập thì danh sách công cụ và schema giống hệt chế độ độc lập, có test giữ.
  - `GET /v1/team/reports?q=`: chuyển `q` (đã bỏ dấu) lên máy chủ. Offline thì lọc các bản sao đã mở
    theo cùng quy tắc (mọi từ). Danh sách tìm kiếm không dùng để xoá bản sao báo cáo đã rút, vì nó
    không trọn.
- **UI:** tab "Nhóm" trong danh sách báo cáo có ô "Tìm trong báo cáo nhóm…" (chờ 300 ms sau khi ngừng
  gõ; giữ danh sách cũ trong lúc chờ kết quả mới).
- **Khác bản thiết kế:**
  - Bỏ dấu bằng Python (`fold`), không dùng extension `unaccent`. `unaccent` không xử lý giống hệt
    FTS5 của app, và hàm bọc IMMUTABLE của nó dễ sai khi đổi từ điển.
  - Không có bảng `jobs`. Worker hỏi thẳng "bộ chunk nào thiếu vector của model máy chủ", nên không
    có việc nào bị mất hay chạy hai lần.
  - Index HNSW không tạo trong migration mà qua admin CLI, theo từng model khi đã có vector. Chưa có
    index thì máy chủ quét tuần tự: kết quả vẫn đúng, chỉ chậm hơn khi kho lớn.
  - Văn bản báo cáo nhóm không đưa vào chỉ mục cho agent. Agent chỉ tìm trong tài liệu, đúng nguyên
    tắc "nội dung của người khác là dữ liệu"; báo cáo chỉ tìm được trong giao diện.
- **Smoke test Docker chưa chạy lại sau S6.** `smoke_test.py` đã có thêm bước: `/meta` báo
  `search=true` và không có model, lưu chunk rồi tìm "NO VAY" ra đúng đoạn có dấu, audit
  `chunk_set.create`.

### Đã làm ở S7, và chỗ khác thiết kế ở trên

- **Tài liệu triển khai** [team-server-deploy.md](team-server-deploy.md):
  - chuẩn bị VPS (SSH chỉ dùng khoá, ufw, cập nhật tự động; Docker bỏ qua ufw nên chỉ publish
    trên loopback);
  - đưa mã lên bằng deploy key chỉ đọc; `.env`; nginx và certbot; tài khoản;
  - kiểm tra sau triển khai (trên VPS và trên hai máy thành viên);
  - cập nhật và quay lui theo `SPINX_SERVER_TAG`; giám sát; nhúng phía máy chủ; nâng cấp Postgres
    bản chính; xử lý sự cố.
- **Sao lưu và khôi phục** (`server/deploy/backup.sh`, `restore.sh`):
  - `pg_dump -Fc` được kiểm bằng `pg_restore --list`; file gốc lấy từ volume;
  - restic đẩy ra ngoài VPS: giữ 30 bản ngày và 8 bản tuần, Chủ nhật kiểm ngẫu nhiên 5% dữ liệu;
  - `restore.sh drill` khôi phục vào database tạm và so số dòng với database đang chạy;
    `restore.sh full` dựng lại cả máy chủ;
  - đã chạy hết vòng sao lưu → khôi phục thử → khôi phục toàn bộ trên container test với đúng các
    role của production.
- **Rà soát bảo mật:** tìm và sửa 3 lỗi mức Medium, mỗi lỗi có test.
  - Khoá đăng nhập bị vượt bằng request song song. Sửa: đếm trước khi kiểm mật khẩu, dưới khoá
    tư vấn theo tên rồi theo IP.
  - Mã điều khiển terminal lọt vào đầu ra `spinx-admin` qua tên máy và model id. Sửa: `printable()`
    cho mọi đầu ra; model id chỉ nhận ASCII in được.
  - Phiên bản bộ bóc tách tự đặt thay số liệu trên mọi máy (mục 3.2). Sửa: giới hạn ở máy chủ và ở
    app, cộng lệnh `fact-set-drop`.
  - Thêm phòng thủ chiều sâu: `limit_req` của nginx (đăng nhập 10 request/phút, API 50 request/s
    mỗi IP), chỉ TLS 1.2/1.3; client báo rõ khi nhận 429.
  - Báo cáo chi tiết nằm ở `pentest/` (tài liệu nội bộ, không đưa lên dịch vụ ngoài).
- **E2E hai máy** (`frontend-rust/e2e/team.e2e.ts`):
  - hai bản app thật (dữ liệu, sidecar, hồ sơ WebView2 riêng) cùng đăng nhập một máy chủ nhóm ở
    localhost, CSDL tạm trên Postgres test;
  - A nạp BCTC rồi chia sẻ phân tích. B chưa từng có file nhưng có số liệu, mở được trang gốc,
    xem và tìm được báo cáo. B đăng xuất thì chạy như chưa từng đăng nhập;
  - tài khoản và mật khẩu sinh ngẫu nhiên mỗi lần chạy; LLM giả lập;
  - cần `SPINX_SERVER_TEST_DATABASE_URL`; sidecar chạy từ mã nguồn, nên build bằng
    `pnpm tauri build --no-bundle` là đủ. Chạy: `pnpm e2e team.e2e.ts`;
  - kết quả ngày 2026-12-21: 7/7 đạt. CSDL tạm tự xoá khi máy chủ test dừng.
- **Khác bản thiết kế:**
  - Không dùng Caddy: nginx của VPS lo TLS (đã chốt từ S3).
  - Chưa ghim image theo digest (rủi ro chấp nhận, xem tài liệu triển khai, mục 16).
- **Chưa làm:** triển khai thật lên VPS. Việc này cần máy, domain và quyết định ai làm.

## 8. Cấu trúc repo và triển khai

```
packages/spinx-contracts/   package spinx_contracts (chuyển từ spinx_backend/contracts/)
server/                     xem server/README.md
  pyproject.toml            spinx-server; phụ thuộc spinx-contracts (path)
  Dockerfile                build từ gốc repo
  src/spinx_server/         app, config, db, deps, security, audit, migrate, blobstore, limits, proxy
    api/                    meta, auth, documents, market, reports, search
    migrations/             Alembic, nằm trong package để image chạy được `spinx-admin migrate`
    admin_cli.py            migrate, check, create-user, set-password, set-role, disable/enable,
                            unlock-user, list-users, list/revoke-token(s), stats, verify-blobs,
                            market-conflicts, market-purge, fact-set-drop, vector-index
    embedding.py, worker.py model nhúng tuỳ chọn (Voyage / Ollama) và spinx-worker
  tests/                    pytest với PostgreSQL thật (deploy/docker-compose.test.yml)
  deploy/                   docker-compose.yml, nginx-spinx-server.conf, initdb/, .env.example,
                            smoke_test.py, backup.sh, restore.sh, backup.env.example
docs/team-server-deploy.md  quy trình triển khai, sao lưu, khôi phục, sự cố (S7)
frontend-rust/e2e/          team.e2e.ts + team-server.ts + team_server.py: E2E hai máy (S7)
```

- **Thư viện máy chủ:** fastapi, uvicorn, SQLAlchemy 2 async + asyncpg, alembic, pgvector,
  argon2-cffi, pydantic-settings, structlog.
- **Image (chọn ở S2):** `pgvector/pgvector:0.8.7-pg18`, `python:3.13-slim`. Chưa
  dùng PostgreSQL 19 và pgvector 1.0 vì cả hai mới ra; nâng cấp khi đã có vài bản vá.
- **Ước lượng tài nguyên:** VPS 2 vCPU / 4 GB / 80 GB đủ cho nhóm nhỏ nếu không nhúng vector phía máy
  chủ.
  - 500 tài liệu chiếm khoảng 5 GB file.
  - Khoảng 400 nghìn chunk × 1024 chiều chiếm khoảng 1,6 GB vector.

## 9. Lộ trình

Mỗi giai đoạn xong thì dừng chờ xác nhận. Không tự commit.

| GĐ | Nội dung |
|---|---|
| S0 | Thiết kế: ADR 0011, tài liệu này, cập nhật lộ trình |
| S1 | (**xong**) Chuẩn bị ở client, **không đổi hành vi**: khung migration SQLite; `extractor_version`; làm giàu `Report`/`Citation`; tách `spinx-contracts`; sửa hai lỗi sẵn có: (a) nạp lại tài liệu để sót dòng `chunks_fts`, (b) `best_facts` so `doc_period` theo chuỗi (`"2025Q4" > "2025FY"`) |
| S2 | (**xong**) Máy chủ khung: schema + Alembic, auth (Argon2id, device token, chống dò mật khẩu), `/meta`, admin CLI, Docker Compose (sau nginx của VPS từ S3), test với Postgres thật |
| S3 | (**xong**) Tài liệu / fact set / chunk / trang OCR qua API; client `team/` (client, service, sync, uploads); lệnh Rust login/logout; thẻ Cài đặt + badge + cột Nguồn |
| S4 | (**xong**) Dữ liệu thị trường qua máy chủ (giá, khối ngoại, hồ sơ) + `market_conflicts` |
| S5 | (**xong**) Chia sẻ báo cáo + tab "Báo cáo nhóm" + mở trích dẫn từ máy chủ |
| S6 | (**xong**) `/search` hybrid trên máy chủ, tuỳ chọn tìm toàn kho cho agent, worker nhúng tuỳ chọn, tìm báo cáo nhóm theo từ |
| S7 | (**xong phần trong repo**) Tài liệu triển khai, sao lưu/khôi phục thử, rà soát bảo mật, E2E hai máy. Còn lại: triển khai thật lên VPS |

## 10. Kiểm thử

**Bất biến chạy độc lập (bắt buộc ở mọi giai đoạn):**

1. Toàn bộ test hiện có vẫn đạt khi không cấu hình `[team]`: Python, Rust, vitest, E2E.
2. **Không gọi máy chủ khi chưa đăng nhập.**
   - Cách làm: một httpx transport báo lỗi nếu có request tới host máy chủ nhóm.
   - Chạy qua: nạp tài liệu mẫu, xem BCTC, chỉ số, giá (DNSE giả), và phân tích với LLM giả.
   - Kỳ vọng: 0 request tới máy chủ, `team_outbox` rỗng, không có task nền `team`.
3. **Đã đăng nhập nhưng máy chủ tắt (cổng đóng).**
   - Mọi luồng ở bước 2 vẫn xong bằng dữ liệu local.
   - Độ trễ thêm không quá một lần connect timeout, nhờ bộ ngắt mạch.
   - Outbox giữ các mục để gửi lại.
4. **Migration:** file SQLite bản cũ được nâng cấp chỉ bằng cách thêm, dữ liệu cũ đọc được nguyên
   vẹn.

**Máy chủ:** pytest với Postgres thật, dùng container `pgvector/pgvector` (cần bật Docker Desktop).

- Auth: sai mật khẩu, khoá tạm, token hết hạn hoặc bị thu hồi, phân quyền theo role.
- Upload: idempotent, sai sha256, sai magic bytes, quá cỡ.
- Fact set trùng version.
- Báo cáo thiếu tài liệu phụ thuộc phải trả 409.
- Search: gộp RRF, lọc theo `model_id`.

**Client với máy chủ thật:**

- Máy A nạp BCTC HPG. Máy B, với data dir riêng, mở HPG phải có ngay số liệu và chunk, không phải
  OCR.
- Máy A chia sẻ báo cáo. Máy B phải xem được và mở được trích dẫn tới trang gốc.

**Rust:** `team_login` không lộ token cho webview; allowlist route đúng; tài khoản keyring mới hoạt
động.

**E2E Playwright:** đăng nhập vào máy chủ test chạy ở localhost bằng tài khoản test sinh trong
fixture, rồi chạy luồng chia sẻ báo cáo.
