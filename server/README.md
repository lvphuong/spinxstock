# spinx-server: máy chủ nhóm (tuỳ chọn)

Máy chủ dùng chung cho một nhóm nhỏ người dùng spinxstock: chia sẻ BCTC đã bóc tách, dữ liệu thị
trường và báo cáo phân tích. App desktop **không cần** máy chủ này: không đăng nhập thì app chạy
local như cũ. Thiết kế ở [`docs/team-server.md`](../docs/team-server.md) và
[ADR 0011](../docs/adr/0011-team-server.md).

Hiện có:
- S2: đăng nhập bằng tài khoản admin cấp, device token, chống dò mật khẩu, `GET /meta`, admin CLI,
  migration Alembic, Docker Compose sau nginx của máy chủ.
- S3: tài liệu và file gốc, fact set, chunk và vector, trang OCR.
- S4: dữ liệu thị trường thành viên lấy bằng key DNSE (giá cuối ngày, khối ngoại, hồ sơ doanh
  nghiệp), kèm bảng `market_conflicts`. Tắt bằng `SPINX_SERVER_SHARE_MARKET_DATA=false`.

Báo cáo và tìm kiếm đến ở S5–S6.

```
server/
  src/spinx_server/   app.py (FastAPI), api/ (meta, auth, documents, market), deps.py (giao thức, token,
                      role), security.py (Argon2id, token), db.py (schema), blobstore.py (file
                      gốc), limits.py (giới hạn body), proxy.py (IP thật sau nginx),
                      admin_cli.py, migrations/
  tests/              pytest với PostgreSQL thật
  deploy/             docker-compose.yml, nginx-spinx-server.conf, initdb/, .env.example,
                      smoke_test.py
  Dockerfile          build từ gốc repo (cần packages/spinx-contracts)
```

## Phát triển

```powershell
cd server
uv sync

# PostgreSQL + pgvector cho test (dữ liệu trong RAM, mất khi dừng)
docker compose -f deploy/docker-compose.test.yml up -d --wait
$env:SPINX_SERVER_TEST_DATABASE_URL = "postgresql+asyncpg://postgres:postgres@127.0.0.1:55432/postgres"

uv run pytest            # thiếu biến trên thì các test cần CSDL bị bỏ qua
uv run ruff check src tests deploy; uv run ruff format --check src tests deploy
uv run mypy src tests deploy/smoke_test.py

docker compose -f deploy/docker-compose.test.yml down
```

Kiểm thử cả cụm triển khai trên máy này: `uv run python deploy/smoke_test.py`.
- Script build image, dựng cụm với role thật từ `initdb/` và gọi API như client.
- Nó gửi header giống nginx (`X-Forwarded-For`) và kiểm tra IP ghi vào `audit_log` là IP thật.
- API mở ở `127.0.0.1:18740` (đổi bằng `--port`). Mật khẩu ngẫu nhiên mỗi lần chạy, chạy xong thì
  xoá cụm (`--keep` để giữ lại).

## Triển khai lên VPS

Tóm tắt; quy trình đầy đủ (tường lửa, sao lưu, khôi phục thử) thuộc S7.

Cách làm giống spinxbook: Docker chỉ mở API ở `127.0.0.1` của VPS. nginx của VPS lo HTTPS
(chứng chỉ certbot) và chuyển request vào cổng đó.

1. Trỏ DNS của domain về VPS. Mở cổng 80 và 443 cho nginx.
2. Cài Docker Engine kèm Compose plugin, rồi chép repo lên VPS.
3. Tạo file cấu hình:
   ```sh
   cd server/deploy
   cp .env.example .env    # điền ba mật khẩu (openssl rand -hex 32)
   chmod 600 .env
   ```
   Cổng mặc định là 8740 (`SPINX_SERVER_PORT`). Đổi nếu cổng này đã có dịch vụ khác dùng.
4. Chạy `docker compose up -d --build`. Lần đầu, `initdb/` tạo role và database, `migrate` đưa
   schema lên bản mới nhất, rồi `api` mới khởi động. Kiểm tra:
   `curl -s http://127.0.0.1:8740/api/v1/meta`.
5. Cấu hình nginx:
   ```sh
   sudo cp nginx-spinx-server.conf /etc/nginx/sites-available/spinx-server
   sudo nano /etc/nginx/sites-available/spinx-server   # đổi team.example.com, cổng nếu đã đổi
   sudo ln -s /etc/nginx/sites-available/spinx-server /etc/nginx/sites-enabled/
   sudo certbot certonly --nginx -d team.example.com    # lấy chứng chỉ
   sudo nginx -t && sudo systemctl reload nginx
   ```
   Mẫu đã có giới hạn body theo route (300 MB cho file gốc, 64 MB cho dữ liệu một tài liệu, 5 MB
   cho phần còn lại), header bảo mật và chuyển hướng HTTP sang HTTPS. Giữ dòng
   `proxy_set_header X-Forwarded-For $remote_addr;`: máy chủ lấy IP thật từ đó để chống dò mật khẩu.
6. Tạo tài khoản admin và kiểm tra:
   ```sh
   docker compose exec api spinx-admin create-user admin --role admin   # hỏi mật khẩu
   docker compose exec api spinx-admin check
   ```

Sau mỗi lần cập nhật mã nguồn: `docker compose up -d --build` (dịch vụ `migrate` tự chạy lại).
File gốc của tài liệu nằm trong volume `blobs`, CSDL trong volume `pgdata`: sao lưu cả hai.

## Quản trị (`spinx-admin`)

Chạy trong container: `docker compose exec api spinx-admin <lệnh>`. Không có trang quản trị web.
Mật khẩu nhập ở prompt, hoặc truyền qua stdin với `--password-stdin`; không bao giờ là tham số
dòng lệnh. Mật khẩu cần ít nhất 12 ký tự. Mọi thay đổi được ghi vào `audit_log`.

| Lệnh | Việc |
|---|---|
| `create-user TÊN [--role admin\|member\|reader] [--display-name ...]` | tạo tài khoản (mặc định `member`) |
| `set-password TÊN [--keep-tokens]` | đổi mật khẩu; mặc định thu hồi mọi phiên |
| `set-role TÊN ROLE` | đổi role |
| `disable-user TÊN` / `enable-user TÊN` | khoá (thu hồi mọi phiên) / mở khoá |
| `unlock-user TÊN` | xoá các lần đăng nhập sai, gỡ khoá tạm |
| `list-users`, `list-tokens [TÊN] [--all]`, `stats` | xem tình hình |
| `verify-blobs [--quick]` | file gốc của tài liệu còn đủ và đúng mã băm không (`--quick`: chỉ xem có file) |
| `market-conflicts [--ticker MÃ] [--limit N]` | các phiên giá/khối ngoại thành viên gửi lên khác bản đang lưu, kèm trường khác nhau |
| `market-purge MÃ [--dataset eod\|foreign\|profile\|all] [--yes]` | xoá dữ liệu thị trường của một mã (vd. khi nguồn sửa hoặc điều chỉnh lịch sử giá); không có `--yes` thì chỉ đếm |
| `revoke-token ID` / `revoke-tokens TÊN` | thu hồi một phiên / mọi phiên của một người |
| `check` | schema đã mới nhất chưa, bản pgvector, role đang kết nối |
| `migrate` | đưa schema lên bản mới nhất. Cần role owner, nên chạy bằng `docker compose run --rm migrate` |

## Bảo mật

- Ra Internet chỉ có nginx của VPS. `api` chỉ mở cổng ở `127.0.0.1`. `db` nằm trên mạng nội bộ
  Docker, không có đường ra vào.
- Mẫu nginx chỉ chuyển `/api/`. `/healthz`, `/docs`, `/openapi.json` không ra ngoài; `/docs` và
  `/openapi.json` cũng tắt hẳn trong app.
- Máy chủ chỉ tin `X-Forwarded-For` khi `SPINX_SERVER_TRUST_PROXY=true` (compose đã bật) và chỉ lấy
  phần tử cuối, là IP nginx thấy. Client tự gửi header này cũng không giả được IP.
- Giới hạn body đặt ở cả nginx lẫn app (413 khi vượt).
- File gốc chỉ nhận PDF hoặc XLSX: kiểm magic bytes và SHA-256 trước khi lưu, không bao giờ mở hay
  phân tích. Tải về luôn là `attachment`, `application/octet-stream`.
- Tài liệu, số liệu và chunk gửi lên được kiểm chặt: id fact phải thuộc tài liệu, mã và nguồn phải
  khớp, không trùng. Mỗi phiên bản fact set chỉ nhận một lần: gửi lại khác nội dung thì máy chủ
  giữ bản đầu và ghi vào `audit_log`.
- `api` kết nối bằng role `spinx_app`: chỉ đọc và ghi dòng, không sửa hay xoá được `audit_log`.
  Migration dùng `spinx_owner`. Extension do superuser tạo trong `initdb/`.
- Mật khẩu băm bằng Argon2id. Device token (`spx_…`) chỉ lưu SHA-256, hết hạn trượt 90 ngày.
- Chống dò mật khẩu:
  - khoá tạm một tên đăng nhập sau 5 lần sai trong 15 phút (tính từ lần đăng nhập đúng gần nhất);
  - khoá tạm một địa chỉ IP sau 20 lần sai;
  - mỗi lần sai làm lần thử sau chờ lâu hơn;
  - tên không tồn tại nhận đúng câu trả lời như sai mật khẩu.
- Lỗi trả về không lặp lại dữ liệu gửi lên (kể cả mật khẩu) hay chi tiết nội bộ.
- Mọi request trừ `/meta` phải gửi `X-Spinx-Team-Protocol: 1` và `X-Spinx-Client-Version`. Client cũ
  hơn `SPINX_SERVER_MIN_CLIENT_VERSION` bị từ chối.

## Phiên bản thành phần

| Thành phần | Bản | Ghi chú |
|---|---|---|
| PostgreSQL + pgvector | `pgvector/pgvector:0.8.7-pg18` | pgvector 0.8.2 trở lên đã vá CVE-2026-3172. Chưa dùng PostgreSQL 19 và pgvector 1.0 vì cả hai mới ra (1.0 ra ngày 2026-12-08); nâng cấp sau khi đã có vài bản vá |
| Python | `python:3.13-slim` | máy dev dùng 3.12 hoặc 3.13 |
