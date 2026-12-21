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
- S5: báo cáo phân tích thành viên chia sẻ (chỉ nhận khi máy chủ đã có mọi tài liệu báo cáo trích
  dẫn), tác giả hoặc admin rút được.

Tìm kiếm đến ở S6.

```
server/
  src/spinx_server/   app.py (FastAPI), api/ (meta, auth, documents, market, reports), deps.py
                      (giao thức, token, role), security.py (Argon2id, token), db.py (schema),
                      blobstore.py (file gốc), limits.py (giới hạn body), proxy.py (IP thật sau
                      nginx), admin_cli.py, migrations/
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

Tóm tắt. Quy trình đầy đủ nằm ở [docs/team-server-deploy.md](../docs/team-server-deploy.md): chuẩn bị
VPS, tường lửa, cập nhật và quay lui, sao lưu, khôi phục thử, sự cố.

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
   Mẫu đã có:
   - giới hạn body theo route (300 MB cho file gốc, 64 MB cho dữ liệu một tài liệu, 5 MB cho phần
     còn lại);
   - giới hạn tần suất (đăng nhập 10 request/phút/IP, API 50 request/s/IP);
   - chỉ TLS 1.2 và 1.3, header bảo mật, chuyển hướng HTTP sang HTTPS.

   Giữ dòng `proxy_set_header X-Forwarded-For $remote_addr;`: máy chủ lấy IP thật từ đó để chống dò
   mật khẩu.
6. Tạo tài khoản admin và kiểm tra:
   ```sh
   docker compose exec api spinx-admin create-user admin --role admin   # hỏi mật khẩu
   docker compose exec api spinx-admin check
   ```

Sau mỗi lần cập nhật mã nguồn: chạy `sudo ./backup.sh`, rồi `docker compose up -d --build` (dịch vụ
`migrate` tự chạy lại).

## Sao lưu và khôi phục

File gốc của tài liệu nằm trong volume `blobs`, CSDL trong volume `pgdata`. Hai script trong
`deploy/` lo cả hai; chạy bằng root trên VPS:

| Lệnh | Việc |
|---|---|
| `sudo ./backup.sh` | `pg_dump` (kiểm đọc lại được) và file gốc vào `/var/backups/spinx`; đẩy lên kho restic nếu `backup.env` có `RESTIC_REPOSITORY` |
| `sudo ./restore.sh drill [DUMP] [BLOBS]` | khôi phục thử vào database tạm, so số dòng với database đang chạy, kiểm đủ file gốc, rồi xoá database tạm |
| `sudo ./restore.sh full DUMP BLOBS --yes` | dựng lại máy chủ từ bản sao lưu (thay database `spinx`) |

Cấu hình (`backup.env`, quyền 600), timer systemd hằng đêm và lịch khôi phục thử hằng tháng: xem
[docs/team-server-deploy.md](../docs/team-server-deploy.md), mục 10 và 11.

## Tìm kiếm

`POST /api/v1/search` luôn có sẵn: tìm theo từ khoá trên văn bản đã bỏ dấu, cộng tìm theo vector
khi có vector cùng model với câu hỏi. Vector do app của thành viên tải lên cùng chunk. Với mỗi câu
hỏi, app gửi kèm vector do model nhúng của nó tính, nếu máy chủ đang có vector của model đó.

**Model nhúng phía máy chủ** (tuỳ chọn, mặc định tắt). Bật khi cần một trong hai việc: thành viên
chưa cấu hình model nhúng vẫn tìm được theo nghĩa, hoặc chunk chưa ai tải vector vẫn có vector.
Điền vào `.env`:

| Biến | Giá trị |
|---|---|
| `SPINX_SERVER_EMBED_PROVIDER` | `none` (mặc định), `voyage` hoặc `ollama` |
| `SPINX_SERVER_EMBED_MODEL` | để trống: `voyage-4` (Voyage) / `bge-m3` (Ollama) |
| `SPINX_SERVER_EMBED_DIM` | số chiều Voyage, mặc định 1024 |
| `SPINX_SERVER_VOYAGE_API_KEY` | key Voyage AI. Voyage tính tiền mọi lần nhúng theo key này |
| `SPINX_SERVER_OLLAMA_URL` | mặc định `http://host.docker.internal:11434` (Ollama chạy trên chính VPS, cần ≥ 8 GB RAM) |

Chọn cùng model với app của nhóm để vector dùng chung được (tên model giống hệt: ví dụ
`api:voyage/voyage-4@1024`). Sau đó:

```sh
docker compose up -d                        # api đọc cấu hình mới, nhúng câu tìm kiếm
docker compose --profile embed up -d        # thêm worker: nhúng các chunk còn thiếu vector
docker compose logs -f worker               # mỗi bộ chunk nhúng xong ghi một dòng
```

Kho lớn (vài chục nghìn chunk trở lên) thì tạo index HNSW cho model đang dùng. Chưa có index thì
máy chủ quét tuần tự: vẫn đúng, chỉ chậm hơn.

```sh
docker compose run --rm migrate spinx-admin vector-index                  # liệt kê model
docker compose run --rm migrate spinx-admin vector-index api:voyage/voyage-4@1024
```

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
| `fact-set-drop SHA256 PHIÊN_BẢN [--yes]` | xoá một bộ số liệu của tài liệu (vd. số liệu bịa); các máy lấy lại bản trước. Không có `--yes` thì chỉ cho xem |
| `revoke-token ID` / `revoke-tokens TÊN` | thu hồi một phiên / mọi phiên của một người |
| `vector-index [MODEL] [--drop]` | không tham số: liệt kê các model có vector (số chiều, số vector, đã có index chưa). Có MODEL: tạo (`--drop`: xoá) index HNSW riêng cho model đó. Cần role owner, nên chạy bằng `docker compose run --rm migrate` |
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
- Phiên bản bộ bóc tách của fact set không được vượt bản máy chủ được build cùng
  (`SPINX_SERVER_MAX_EXTRACTOR_VERSION`, mặc định `EXTRACTOR_VERSION` của hợp đồng). Lý do: phiên bản
  cao hơn thay số liệu trên máy mọi người. Phía app, tài liệu người dùng tự nạp cũng chỉ nhận phiên
  bản mà app biết.
- `api` kết nối bằng role `spinx_app`: chỉ đọc và ghi dòng, không sửa hay xoá được `audit_log`.
  Migration dùng `spinx_owner`. Extension do superuser tạo trong `initdb/`.
- Mật khẩu băm bằng Argon2id. Device token (`spx_…`) chỉ lưu SHA-256, hết hạn trượt 90 ngày.
- Chống dò mật khẩu:
  - nginx giới hạn 10 request đăng nhập/phút/IP;
  - mỗi lần thử được đếm trước khi kiểm mật khẩu, dưới khoá tư vấn theo tên rồi theo IP, nên gửi
    song song cũng không vượt được ngưỡng;
  - khoá tạm một tên đăng nhập sau 5 lần sai trong 15 phút (tính từ lần đăng nhập đúng gần nhất);
  - khoá tạm một địa chỉ IP sau 20 lần sai;
  - mỗi lần sai làm lần thử sau chờ lâu hơn;
  - tên không tồn tại nhận đúng câu trả lời như sai mật khẩu.
- Lỗi trả về không lặp lại dữ liệu gửi lên (kể cả mật khẩu) hay chi tiết nội bộ.
- `spinx-admin` thay ký tự điều khiển trong mọi thứ nó in bằng `?`: tên máy, model id và tên file do
  thành viên gửi không chèn được mã điều khiển vào terminal của quản trị viên. Model id chỉ nhận
  ASCII in được.
- Mọi request trừ `/meta` phải gửi `X-Spinx-Team-Protocol: 1` và `X-Spinx-Client-Version`. Client cũ
  hơn `SPINX_SERVER_MIN_CLIENT_VERSION` bị từ chối.

## Phiên bản thành phần

| Thành phần | Bản | Ghi chú |
|---|---|---|
| PostgreSQL + pgvector | `pgvector/pgvector:0.8.7-pg18` | pgvector 0.8.2 trở lên đã vá CVE-2026-3172. Chưa dùng PostgreSQL 19 và pgvector 1.0 vì cả hai mới ra (1.0 ra ngày 2026-12-08); nâng cấp sau khi đã có vài bản vá |
| Python | `python:3.13-slim` | máy dev dùng 3.12 hoặc 3.13 |
