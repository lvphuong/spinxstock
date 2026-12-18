# spinx-server: máy chủ nhóm (tuỳ chọn)

Máy chủ dùng chung cho một nhóm nhỏ người dùng spinxstock: chia sẻ BCTC đã bóc tách, dữ liệu thị
trường và báo cáo phân tích. App desktop **không cần** máy chủ này: không đăng nhập thì app chạy
local như cũ. Thiết kế ở [`docs/team-server.md`](../docs/team-server.md) và
[ADR 0011](../docs/adr/0011-team-server.md).

Hiện có (S2): đăng nhập bằng tài khoản admin cấp, device token, chống dò mật khẩu, `GET /meta`,
admin CLI, migration Alembic, Docker Compose với Caddy. Tài liệu, số liệu, thị trường, báo cáo và
tìm kiếm đến ở S3–S6.

```
server/
  src/spinx_server/   app.py (FastAPI), api/ (meta, auth), deps.py (giao thức, token, role),
                      security.py (Argon2id, token), db.py (schema), admin_cli.py, migrations/
  tests/              pytest với PostgreSQL thật
  deploy/             docker-compose.yml, Caddyfile, initdb/, .env.example, smoke_test.py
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

Kiểm thử cả cụm triển khai trên máy này (build image, Caddy với CA local, role thật từ
`initdb/`, gọi HTTPS như client): `uv run python deploy/smoke_test.py`. Script dùng cổng
18080/18443 (đổi bằng `--http-port`/`--https-port`), mật khẩu ngẫu nhiên mỗi lần chạy, chạy xong
thì xoá cụm.

## Triển khai lên VPS

Tóm tắt; quy trình đầy đủ (tường lửa, sao lưu, khôi phục thử) thuộc S7.

1. Trỏ DNS của domain về VPS. Mở cổng 80 và 443 (Caddy cần cả hai để lấy chứng chỉ Let's Encrypt).
2. Cài Docker Engine kèm Compose plugin, rồi chép repo lên VPS.
3. Tạo file cấu hình:
   ```sh
   cd server/deploy
   cp .env.example .env    # điền SPINX_DOMAIN và ba mật khẩu (openssl rand -hex 32)
   chmod 600 .env
   ```
4. Chạy `docker compose up -d --build`. Lần đầu, `initdb/` tạo role và database, `migrate` đưa
   schema lên bản mới nhất, rồi `api` và `caddy` mới khởi động.
5. Tạo tài khoản admin và kiểm tra:
   ```sh
   docker compose exec api spinx-admin create-user admin --role admin   # hỏi mật khẩu
   docker compose exec api spinx-admin check
   ```

Sau mỗi lần cập nhật mã nguồn: `docker compose up -d --build` (dịch vụ `migrate` tự chạy lại).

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
| `revoke-token ID` / `revoke-tokens TÊN` | thu hồi một phiên / mọi phiên của một người |
| `check` | schema đã mới nhất chưa, bản pgvector, role đang kết nối |
| `migrate` | đưa schema lên bản mới nhất. Cần role owner, nên chạy bằng `docker compose run --rm migrate` |

## Bảo mật

- Chỉ Caddy mở cổng ra ngoài. `db` và `api` nằm trên mạng nội bộ Docker, không có đường ra Internet.
  `/healthz` và `/docs` không đi qua Caddy.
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
| Caddy | `caddy:2.11.9` | |
| Python | `python:3.13-slim` | máy dev dùng 3.12 hoặc 3.13 |
