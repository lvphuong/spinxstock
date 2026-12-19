# ADR 0011 — Máy chủ nhóm: Postgres + kho file + RAG, đăng nhập tuỳ chọn

- Trạng thái: Chấp nhận về thiết kế (2026-12-18). Triển khai theo giai đoạn S1–S7, mỗi giai đoạn
  chờ xác nhận.
- Thiết kế chi tiết: [`docs/team-server.md`](../team-server.md).

## Bối cảnh

Tới GĐ5, spinxstock là app một người dùng:

- mọi dữ liệu nằm trong SQLite local (`storage/db.py`) và thư mục `documents/`;
- chưa có khái niệm người dùng, thiết bị, đồng bộ hay máy chủ từ xa.

Một nhóm nhỏ nội bộ cần dùng chung dữ liệu:

- Cache số liệu BCTC đã bóc tách, giá EOD, khối ngoại, hồ sơ doanh nghiệp. Nhờ đó người sau không
  phải OCR lại hay gọi lại DNSE.
- Chia sẻ tài liệu gốc và chỉ mục RAG.
- Chia sẻ báo cáo phân tích theo mã.

Luồng mong muốn khi cần BCTC:

1. tìm trên máy chủ nhóm;
2. không có thì lấy từ nguồn khác;
3. lấy được thì tải ngược lên cho người khác.

Các ràng buộc người dùng đã chốt:

1. **Đăng nhập là tuỳ chọn và không được ảnh hưởng chế độ chạy độc lập.** Không đăng nhập thì app
   chạy y như hiện tại, chỉ dùng dữ liệu local.
2. Máy chủ đặt trên VPS mở Internet, có domain, truy cập qua HTTPS công khai.
3. Tài khoản do admin cấp. Mỗi máy nhận một token riêng, thu hồi được.
4. Chia sẻ cả dữ liệu thị trường lấy bằng key DNSE cá nhân, bật mặc định. Chưa tìm được điều khoản
   DNSE về việc chia sẻ lại dữ liệu này; người dùng chấp nhận rủi ro. Máy chủ có công tắc tắt.

## Quyết định

### Local-first, máy chủ là một tầng tuỳ chọn

- SQLite local vẫn là nguồn chính của client. Dữ liệu lấy từ máy chủ được chép về local, nên vẫn
  dùng được khi offline.
- Khi chưa đăng nhập, `Runtime.team()` trả `None`. Khi đó:
  - không có request nào tới máy chủ;
  - không có task nền nào chạy;
  - bảng đồng bộ không được dùng tới.

  Cách này theo đúng quy ước đang có: DNSE thiếu key thì `configured=False`.
- Khi đã đăng nhập mà máy chủ lỗi, client không chặn người dùng:
  - timeout ngắn;
  - bộ ngắt mạch, coi như offline 60 s;
  - tải lên qua hàng đợi `team_outbox` bền vững, có mạng thì gửi lại.
- Thứ tự tra BCTC: local → máy chủ nhóm → nguồn khác (hiện là file người dùng nạp) → tải lên.
- Thứ tự tra giá: cache local → máy chủ nhóm → DNSE → tải lên.

### Đối tượng bất biến, định danh theo nội dung

| Đối tượng | Định danh |
|---|---|
| Tài liệu | sha256 của file, đã giống nhau trên mọi máy |
| Số liệu bóc tách | fact set gắn với `(sha256, extractor_version)`, version cao hơn thắng |
| Chunk RAG | chunk set theo tài liệu, máy chủ tự đặt định danh. ID chunk local phụ thuộc cấu hình nên không dùng |
| Báo cáo | không sửa được, chỉ rút lại (xoá mềm) hoặc thay bằng bản mới (`supersedes`) |

Nhờ vậy gần như không có xung đột đồng bộ. Fact tốt nhất vẫn được chọn lúc đọc bằng
`Database.best_facts`. Máy chủ chỉ giữ fact set thô.

### Máy chủ không phân tích PDF

Máy chủ chỉ lưu file và dữ liệu client đã bóc tách. Lợi ích:

- không phải OCR;
- không cần PyMuPDF (AGPL) trên máy chủ;
- không phân tích file lạ nhận từ Internet.

File tải lên được kiểm sha256, magic bytes và kích thước, và không bao giờ được mở ra đọc hay chạy.

### Thành phần

- **Máy chủ** (`server/`, package `spinx_server`):
  - FastAPI, SQLAlchemy 2 async + asyncpg, Alembic;
  - PostgreSQL + pgvector (≥ 0.8.2) + `unaccent` + `citext`;
  - blob store trên volume, định danh theo sha256;
  - hàng đợi job bằng Postgres (`FOR UPDATE SKIP LOCKED`);
  - chạy bằng Docker Compose; API chỉ mở ở `127.0.0.1` của VPS, nginx của VPS lo TLS (certbot) và
    chuyển request vào, giống spinxbook. Ban đầu chọn Caddy; người dùng đổi sang nginx ngày
    2026-12-19.
- **Hợp đồng dùng chung:** tách `spinx_backend/contracts/` thành package `packages/spinx-contracts`
  (`spinx_contracts`), để server dùng mà không kéo theo PyMuPDF/OCR. Vẫn một nguồn hợp đồng như
  ADR 0003.
- **Client gọi máy chủ từ Python** (`spinx_backend/team/`, httpx). Lý do:
  - Python đã làm mọi lời gọi HTTPS ra ngoài;
  - `reqwest` của lõi Rust build không có TLS, chỉ phục vụ loopback;
  - CSP của webview chặn gọi ra ngoài.
- **Rust chỉ cất token** vào Windows Credential Manager, ở tài khoản `team_server_token`. Rust vẫn là
  bên duy nhất ghi khoá, như ADR 0005.
  - Lệnh `team_login` / `team_logout` gọi route nội bộ của sidecar, không nằm trong danh sách trắng
    của webview.
  - Token không bao giờ tới webview.
- **Token** là chuỗi opaque `spx_…`:
  - máy chủ lưu dạng hash;
  - hết hạn trượt 90 ngày, thu hồi được từng máy;
  - đủ ngắn so với giới hạn 2560 byte của Credential Manager. Đây là lý do không dùng JWT.
- **Mật khẩu:**
  - băm bằng Argon2id;
  - giới hạn số lần sai theo username và theo IP;
  - quản lý người dùng chỉ qua CLI trên VPS, không có trang admin trên web.

### Chia sẻ báo cáo và RAG

- Báo cáo chỉ lên máy chủ khi người dùng bấm "Chia sẻ lên nhóm". Tự động chia sẻ là tuỳ chọn, mặc
  định tắt.
- Máy chủ từ chối báo cáo nếu trích dẫn trỏ tới tài liệu nó chưa có. Nhờ vậy người nhận luôn mở được
  trích dẫn.
- `Report` và `Citation` có thêm trường tuỳ chọn, để người nhận xem và kiểm lại được:
  - câu hỏi đầy đủ, model thực trả lời, effort, usage;
  - mốc dữ liệu, phiên bản app;
  - tác giả;
  - nhãn, giá trị và đại lượng của từng trích dẫn.
- RAG trên máy chủ:
  - hybrid gồm `tsvector` trên văn bản bỏ dấu và pgvector cosine, gộp bằng RRF k=60, giống
    `rag/store.py`;
  - vector theo `model_id`, chỉ so vector cùng model;
  - vector do client đóng góp, worker nhúng phía máy chủ là tuỳ chọn.
- Đồng bộ theo mã chép chunk và vector về local, nên công cụ `search_documents` dùng được offline.
- Nội dung do người khác đóng góp là dữ liệu, không phải lệnh. Báo cáo nhóm không được đưa vào agent
  như dữ kiện, và bước kiểm tra số liệu (ADR 0008) không chấp nhận số lấy từ báo cáo nhóm.

### Bảo mật khi mở Internet

- Ra Internet chỉ có nginx của VPS (80/443). api chỉ mở cổng ở `127.0.0.1`, Postgres nằm trong
  mạng nội bộ Docker.
- Tường lửa chỉ mở 22/80/443. SSH chỉ dùng khoá.
- HSTS. Tắt `/docs` ở production.
- Giới hạn kích thước body.
- Có audit log.
- `pg_dump` và blob được sao lưu offsite hằng ngày, có quy trình khôi phục thử.
- Không bao giờ tải lên API key, `settings.toml`, đường dẫn tuyệt đối hay log.

## Hệ quả

- (+) Người sau mở một mã đã có người nạp thì có số liệu và chỉ mục ngay, không phải OCR. Giá đã có
  trên máy chủ thì không tốn hạn mức DNSE.
- (+) Báo cáo nhóm mở được trích dẫn tới tận trang gốc trên mọi máy, nhờ định danh sha256.
- (+) Chế độ độc lập giữ nguyên. Toàn bộ test hiện có phải đạt khi không cấu hình `[team]`, và có
  test chứng minh không có request nào tới máy chủ khi chưa đăng nhập.
- (−) Thêm một hệ thống phải vận hành: VPS, chứng chỉ, sao lưu, cập nhật bảo mật, quản lý tài
  khoản.
- (−) Phải chuẩn bị ở client trước (S1):
  - khung migration SQLite, vì hiện `schema_version` chưa từng được đọc;
  - `extractor_version`;
  - tách package hợp đồng;
  - sửa hai lỗi sẵn có: nạp lại tài liệu để sót dòng `chunks_fts`, và `best_facts` so `doc_period`
    theo chuỗi.
- (−) Dữ liệu do thành viên đóng góp được tin ở mức "nhóm tin cậy". Máy chủ kiểm hợp đồng và nguồn
  gốc nhưng không bóc tách lại để đối chiếu. Phiên giá trùng mà khác giá trị được ghi vào
  `market_conflicts` để admin xem.
- (−) Rủi ro điều khoản khi chia sẻ dữ liệu DNSE do người dùng chấp nhận. Có công tắc tắt phía máy
  chủ nếu cần.
