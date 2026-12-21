# Triển khai máy chủ nhóm lên VPS

Tài liệu vận hành cho người dựng và trông máy chủ nhóm: chuẩn bị VPS, cài đặt, cập nhật, sao lưu,
khôi phục, xử lý sự cố. Thiết kế nằm ở [team-server.md](team-server.md); lệnh quản trị và biến cấu
hình nằm ở [server/README.md](../server/README.md).

Máy chủ nhóm là tầng tuỳ chọn. Máy chủ hỏng, đang cập nhật hay bị tắt thì các máy thành viên vẫn
chạy bằng dữ liệu local, và phần chờ tải lên được giữ để gửi sau.

## 1. Yêu cầu

| Hạng mục | Tối thiểu | Ghi chú |
|---|---|---|
| VPS | 2 vCPU, 4 GB RAM, 80 GB SSD | Đủ cho nhóm nhỏ khi máy chủ không tự nhúng (embedding). Muốn chạy Ollama bge-m3 trên VPS thì cần từ 8 GB RAM |
| Hệ điều hành | Ubuntu Server 24.04 LTS | Các lệnh dưới đây viết cho Ubuntu |
| Domain | Một tên miền con, ví dụ `team.example.com` | Trỏ bản ghi A/AAAA về IP của VPS trước khi lấy chứng chỉ |
| Sao lưu ngoài VPS | Một kho restic: máy chủ SFTP khác hoặc dịch vụ lưu trữ tương thích S3 | Bản sao lưu nằm trên chính VPS sẽ mất cùng VPS |

Ước lượng dung lượng: 500 tài liệu chiếm khoảng 5 GB file gốc. Khoảng 400 nghìn chunk, mỗi chunk
một vector 1024 chiều, chiếm khoảng 1,6 GB trong Postgres.

## 2. Chuẩn bị VPS

Đăng nhập bằng tài khoản có `sudo`, không dùng `root` trực tiếp.

1. **SSH chỉ dùng khoá.**
   - Chép khoá công khai của bạn vào `~/.ssh/authorized_keys`.
   - Trong `/etc/ssh/sshd_config`, đặt `PasswordAuthentication no` và `PermitRootLogin no`.
   - Chạy `sudo systemctl reload ssh`.
   - Giữ phiên SSH hiện tại cho tới khi đã thử đăng nhập bằng khoá ở một cửa sổ khác.
2. **Tường lửa.**
   ```sh
   sudo ufw default deny incoming
   sudo ufw allow OpenSSH
   sudo ufw allow 80/tcp
   sudo ufw allow 443/tcp
   sudo ufw enable
   ```
   Docker tự ghi luật iptables và **bỏ qua ufw** với mọi cổng được publish. Vì vậy compose chỉ
   publish API trên `127.0.0.1`, còn Postgres không publish cổng nào. Đừng sửa thành `0.0.0.0`.
3. **Cập nhật bảo mật tự động:** `sudo apt install unattended-upgrades`, rồi
   `sudo dpkg-reconfigure -plow unattended-upgrades`.
4. **Docker Engine và Compose plugin:** cài từ kho apt của Docker theo hướng dẫn chính thức
   (docs.docker.com, mục *Install Docker Engine on Ubuntu*). Kiểm tra bằng `docker compose version`.
5. **nginx và certbot:** `sudo apt install nginx certbot python3-certbot-nginx`.
6. **restic** (cho sao lưu ngoài VPS): `sudo apt install restic`.

## 3. Đưa mã nguồn lên VPS

Repo mã nguồn là private. Chọn một trong hai cách:

- **Deploy key (khuyên dùng).** Đây là khoá SSH chỉ đọc, gắn với đúng một repo:
  ```sh
  sudo mkdir -p /opt/spinxstock && sudo chown "$USER" /opt/spinxstock
  ssh-keygen -t ed25519 -f ~/.ssh/spinxstock_deploy -N ""
  cat ~/.ssh/spinxstock_deploy.pub   # thêm vào GitHub: repo → Settings → Deploy keys, KHÔNG tick "Allow write access"
  GIT_SSH_COMMAND="ssh -i ~/.ssh/spinxstock_deploy" \
    git clone git@github.com:<chủ-repo>/spinxstock.git /opt/spinxstock
  cd /opt/spinxstock && git config core.sshCommand "ssh -i ~/.ssh/spinxstock_deploy"
  git checkout <tag phát hành>
  ```
- **Chép một bản đóng gói, không để VPS truy cập repo.** Trên máy phát triển:
  ```sh
  git archive --format=tar.gz -o spinxstock-<tag>.tar.gz <tag>
  scp spinxstock-<tag>.tar.gz <vps>:/tmp/
  ```
  Trên VPS, giải nén vào `/opt/spinxstock`.

Image được build từ mã này ngay trên VPS. Không cần registry.

## 4. Cấu hình và khởi động

```sh
cd /opt/spinxstock/server/deploy
cp .env.example .env
chmod 600 .env
nano .env
```

- Điền ba mật khẩu `POSTGRES_PASSWORD`, `SPINX_OWNER_PASSWORD`, `SPINX_APP_PASSWORD`. Mỗi mật khẩu
  sinh bằng `openssl rand -hex 32`, và ba mật khẩu phải khác nhau.
- Bỏ dấu `#` trước `SPINX_SERVER_TAG` và đặt nó bằng tag phát hành (ví dụ `0.3.0`). Nhờ vậy image
  cũ vẫn còn để quay lui (mục 8).
- Các biến tuỳ chọn có chú thích ngay trong `.env.example`.
- `.env` không bao giờ được commit.

```sh
docker compose up -d --build
docker compose ps                                    # db, api: healthy; migrate: exited (0)
curl -s http://127.0.0.1:8740/api/v1/meta            # tên, phiên bản, giao thức
```

Lần đầu khởi động:
1. `initdb/` tạo role và database.
2. `migrate` đưa schema lên bản mới nhất.
3. Sau đó `api` mới chạy.

## 5. nginx và HTTPS

```sh
sudo cp nginx-spinx-server.conf /etc/nginx/sites-available/spinx-server
sudo nano /etc/nginx/sites-available/spinx-server     # đổi team.example.com; đổi cổng nếu đã đổi SPINX_SERVER_PORT
sudo ln -s /etc/nginx/sites-available/spinx-server /etc/nginx/sites-enabled/
sudo certbot certonly --nginx -d team.example.com
sudo nginx -t && sudo systemctl reload nginx
```

Mẫu cấu hình đã có:
- chuyển hướng HTTP sang HTTPS;
- chỉ cho TLS 1.2 và 1.3;
- HSTS và header bảo mật;
- giới hạn body theo route (300 MB cho file gốc, 64 MB cho dữ liệu một tài liệu, 5 MB cho phần còn
  lại);
- giới hạn tần suất: đăng nhập 10 request/phút/IP, API 50 request/s/IP.

Hai dòng phải giữ nguyên:
- `proxy_set_header X-Forwarded-For $remote_addr;`. Máy chủ lấy IP thật từ đó để khoá IP dò mật
  khẩu.
- Khối `limit_req_zone` ở đầu file. Nó thuộc ngữ cảnh `http`; file trong `sites-enabled` đã được
  `include` vào đó.

certbot tự gia hạn chứng chỉ bằng timer của nó. Kiểm tra bằng `sudo certbot renew --dry-run`.

## 6. Tài khoản

```sh
cd /opt/spinxstock/server/deploy
docker compose exec api spinx-admin create-user admin --role admin                   # hỏi mật khẩu
docker compose exec api spinx-admin create-user lan --display-name "Lan" --role member
docker compose exec api spinx-admin check
```

- Mật khẩu cần ít nhất 12 ký tự. Nên dùng chuỗi do trình quản lý mật khẩu sinh.
- Gửi mật khẩu cho thành viên qua một kênh riêng, không gửi cùng tin nhắn với URL.
- Role:
  - `reader`: chỉ đọc;
  - `member`: được tải lên và chia sẻ;
  - `admin`: thêm quyền rút báo cáo của người khác.

**Thành viên đăng nhập** trong app: Cài đặt → Máy chủ nhóm, nhập URL `https://team.example.com`,
tài khoản và mật khẩu. Token được cất trong Windows Credential Manager. Mật khẩu không được lưu ở
đâu.

## 7. Kiểm tra sau triển khai

Trên VPS:

1. `sudo ss -ltnp`: chỉ 22, 80, 443 nghe công khai; cổng 8740 chỉ nghe trên `127.0.0.1`. Postgres
   không có cổng nào trên host.
2. `docker compose config | grep TRUST_PROXY`: có `SPINX_SERVER_TRUST_PROXY: "true"`.
3. `curl -I https://team.example.com/docs` trả 404. `curl -s https://team.example.com/api/v1/meta`
   trả đúng phiên bản.
4. Thử chống dò mật khẩu bằng một tên **không tồn tại**, để không khoá tài khoản thật:
   ```sh
   for i in $(seq 15); do
     curl -s -o /dev/null -w '%{http_code} %{content_type}\n' -X POST \
       https://team.example.com/api/v1/auth/login \
       -H 'Content-Type: application/json' -H 'X-Spinx-Team-Protocol: 1' \
       -H 'X-Spinx-Client-Version: 0.3.0' \
       -d '{"username":"khong-ton-tai","password":"sai-mat-khau-thu","device_name":"kiem-tra"}'
   done
   ```
   Kết quả mong đợi:
   - 5 lần đầu: `401`;
   - từ lần thứ 6: `429 application/json` (máy chủ khoá tên đăng nhập);
   - từ khoảng lần thứ 12: `429 text/html` (giới hạn tần suất của nginx).

   Các lần sai này tự hết hạn sau 15 phút.
5. `sudo ./backup.sh` chạy hết không lỗi, rồi `sudo ./restore.sh drill` báo khớp (mục 10, 11).

Trên hai máy thành viên, dùng hai tài khoản khác nhau:

1. Máy A đăng nhập. Badge "Nhóm" hiện ở thanh trên.
2. A nạp một BCTC. Trong Cài đặt → Máy chủ nhóm, số mục chờ tải lên về 0.
3. Máy B mở cùng mã. Số liệu có ngay mà không phải OCR. Cột Nguồn của tài liệu ghi
   "Nhóm · <tên A>".
4. B bấm một trích dẫn tới trang PDF. Bản gốc được tải từ máy chủ và mở đúng trang.
5. A chạy phân tích rồi bấm "Chia sẻ lên nhóm". B thấy báo cáo trong tab Nhóm, mở được trích dẫn,
   và tìm được báo cáo bằng ô tìm kiếm.
6. Chạy `docker compose stop api`. A vẫn mở được mã và chạy phân tích bằng dữ liệu local. Chạy
   `docker compose start api`: các mục chờ được gửi tiếp.
7. B đăng xuất. App chạy y như chưa từng đăng nhập (chế độ local).

## 8. Cập nhật và quay lui

```sh
cd /opt/spinxstock/server/deploy
sudo ./backup.sh                                     # luôn sao lưu trước: migration chỉ đi tới
git -C /opt/spinxstock fetch --tags && git -C /opt/spinxstock checkout <tag mới>
sed -i 's/^SPINX_SERVER_TAG=.*/SPINX_SERVER_TAG=<tag mới>/' .env
docker compose up -d --build                         # migrate tự chạy trước api
docker compose exec api spinx-admin check
```

Cách quay lui phụ thuộc vào việc bản mới có đổi schema hay không:

- **Bản mới không đổi schema** (`check` báo cùng revision): đặt lại `SPINX_SERVER_TAG` cũ rồi chạy
  `docker compose up -d`, không `--build`. Image cũ vẫn còn trên máy.
- **Bản mới có migration:**
  1. checkout tag cũ và đặt lại `SPINX_SERVER_TAG` cũ;
  2. chạy `sudo ./restore.sh full <bản dump vừa tạo> /var/backups/spinx/blobs --yes`.

Ứng dụng của thành viên cũ hơn `SPINX_SERVER_MIN_CLIENT_VERSION` bị từ chối và báo cần cập nhật.
Chỉ nâng biến này khi mọi người đã có bản app mới.

**Phiên bản bộ bóc tách.** Máy chủ chỉ nhận bộ số liệu có phiên bản bộ bóc tách không vượt bản nó
được build cùng. Lý do: một phiên bản cao hơn sẽ thay số liệu trên máy mọi người. Khi phát hành app
có bộ bóc tách mới, hãy cập nhật máy chủ trước. Nếu chưa cập nhật được, tạm đặt
`SPINX_SERVER_MAX_EXTRACTOR_VERSION` bằng phiên bản mới rồi chạy `docker compose up -d`.

## 9. Giám sát và log

| Xem gì | Lệnh |
|---|---|
| Trạng thái dịch vụ | `docker compose ps` |
| Log API (JSON, xoay vòng 3 × 10 MB) | `docker compose logs --since 1h api` |
| Truy cập và lỗi HTTP | `/var/log/nginx/access.log`, `/var/log/nginx/error.log`. Nhiều 401 hay 429 liên tiếp từ một IP là dấu hiệu dò mật khẩu |
| Số người dùng, phiên, tài liệu, đăng nhập 24 giờ qua | `docker compose exec api spinx-admin stats` |
| File gốc còn đủ và đúng mã băm | `docker compose exec api spinx-admin verify-blobs` (`--quick`: chỉ xem có file) |
| Dung lượng | `df -h`, `docker system df` |
| Sao lưu đêm qua | `journalctl -u spinx-backup --since yesterday` |

Muốn có cảnh báo khi máy chủ chết: đặt một dịch vụ giám sát uptime gọi
`https://team.example.com/api/v1/meta` mỗi 5 phút.

## 10. Sao lưu

`backup.sh` làm lần lượt:
1. Sao lưu CSDL bằng `pg_dump` (định dạng custom), và kiểm bản dump đọc được bằng `pg_restore --list`.
2. Sao lưu file gốc trong volume `blobs`.
3. Nếu đã cấu hình kho restic: đẩy cả hai lên đó, giữ 30 bản hằng ngày và 8 bản hằng tuần. Mỗi
   Chủ nhật, kiểm ngẫu nhiên 5% dữ liệu trong kho.

Nếu chưa có restic, script vẫn chép file vào `/var/backups/spinx` và in cảnh báo. Bản đó mất cùng
VPS.

**Cấu hình một lần:**

```sh
cd /opt/spinxstock/server/deploy
sudo cp backup.env.example backup.env && sudo chmod 600 backup.env && sudo nano backup.env
sudo sh -c 'umask 077; openssl rand -base64 32 > /root/.spinx-restic-password'
sudo sh -c 'set -a; . ./backup.env; set +a; restic init'      # tạo kho (một lần)
sudo ./backup.sh                                               # chạy thử
```

**Cất một bản mật khẩu restic ngoài VPS**, ví dụ trong trình quản lý mật khẩu. Mất mật khẩu đó thì
không đọc được bản sao lưu nào. Với kho SFTP, máy SFTP phải nhận khoá SSH của `root` trên VPS.

**Chạy hằng đêm bằng systemd:**

```ini
# /etc/systemd/system/spinx-backup.service
[Unit]
Description=spinxstock team server backup
Wants=docker.service
After=docker.service

[Service]
Type=oneshot
WorkingDirectory=/opt/spinxstock/server/deploy
ExecStart=/bin/bash /opt/spinxstock/server/deploy/backup.sh
Nice=10
IOSchedulingClass=idle
```

```ini
# /etc/systemd/system/spinx-backup.timer
[Unit]
Description=Nightly spinxstock team server backup

[Timer]
OnCalendar=*-*-* 02:30:00 Asia/Ho_Chi_Minh
RandomizedDelaySec=15m
Persistent=true

[Install]
WantedBy=timers.target
```

```sh
sudo systemctl daemon-reload
sudo systemctl enable --now spinx-backup.timer
systemctl list-timers spinx-backup.timer
```

`ExecStart` gọi qua `/bin/bash`, nên script không cần quyền thực thi trên đĩa. Bản checkout từ Git
trên Windows có thể mất bit này.

## 11. Khôi phục thử hằng tháng

Một bản sao lưu chưa từng được khôi phục thử thì chưa thể coi là bản sao lưu. Mỗi tháng, chạy:

```sh
cd /opt/spinxstock/server/deploy
sudo ./restore.sh drill                       # bản dump mới nhất trong /var/backups/spinx/db
```

Script khôi phục vào database tạm `spinx_restore_drill` nằm cạnh database đang chạy. Sau đó nó:
- so revision schema và số dòng từng bảng với database đang chạy;
- kiểm thư mục file gốc có đủ mọi file mà bản dump nhắc tới;
- xoá database tạm.

Database đang chạy không bị đụng tới.

Tháng nào cũng nên thử thêm một lần **lấy từ kho restic**, vì đó mới là bản còn lại khi mất VPS.
restic giữ đường dẫn tuyệt đối, nên file nằm dưới `--target` theo đúng đường dẫn gốc:

```sh
sudo sh -c 'set -a; . ./backup.env; set +a; restic snapshots --tag spinx'
sudo sh -c 'set -a; . ./backup.env; set +a; restic restore latest --tag spinx --target /root/spinx-restore'
sudo ./restore.sh drill /root/spinx-restore/var/backups/spinx/db/spinx-<thời điểm>.dump \
                       /root/spinx-restore/var/lib/docker/volumes/spinx-team_blobs/_data
sudo rm -rf /root/spinx-restore
```

Ghi lại ngày chạy và kết quả, ví dụ trong một file ghi chú vận hành.

## 12. Khôi phục toàn bộ trên VPS mới

1. Làm mục 2 đến 4 trên VPS mới. Mật khẩu trong `.env` cũ hay mới đều được, vì bản dump không chứa
   role. Chạy `docker compose up -d --build` một lần để tạo role và database rỗng.
2. Lấy bản sao lưu về. Với restic thì làm như lệnh `restic restore` ở mục 11.
3. Khôi phục:
   ```sh
   sudo ./restore.sh full <file .dump> <thư mục blobs> --yes
   ```
   Script làm lần lượt:
   1. dừng api và worker;
   2. tạo lại database `spinx` và nạp bản dump;
   3. chép file gốc vào volume, trao quyền cho user của image;
   4. bật lại mọi thứ, rồi chạy `verify-blobs` và `stats`.
4. Trỏ DNS sang IP mới, rồi làm mục 5 (nginx, certbot).
5. Thành viên không phải đăng nhập lại: token nằm trong CSDL đã khôi phục. Mất CSDL thì mọi token
   mất theo, và mỗi người đăng nhập lại.

## 13. Sự cố

| Tình huống | Làm gì |
|---|---|
| Máy của thành viên bị mất hay lộ | `spinx-admin revoke-tokens <tên>`, rồi `spinx-admin set-password <tên>` và gửi mật khẩu mới qua kênh riêng |
| Nghi tài khoản bị chiếm | `spinx-admin disable-user <tên>` (thu hồi mọi phiên), rồi xem `audit_log` (lệnh dưới bảng) |
| Bị dò mật khẩu | Xem 401/429 trong log nginx. Khoá theo tài khoản và theo IP tự gỡ sau 15 phút; gỡ sớm bằng `spinx-admin unlock-user <tên>`. Chặn hẳn một IP: `sudo ufw deny from <ip>` |
| Một bộ số liệu sai hoặc bịa | Tìm phiên bản và người tải lên (lệnh dưới bảng), rồi `spinx-admin fact-set-drop <sha256> <phiên bản>`: lần đầu chỉ xem trước, thêm `--yes` để xoá. Máy đã nhận bộ đó trước khi xoá thì vẫn giữ nó: trên máy đó, xoá tài liệu ở màn hình Tài liệu rồi mở lại mã để đồng bộ lại |
| Dữ liệu giá hay khối ngoại sai | `spinx-admin market-conflicts --ticker <mã>`, rồi `spinx-admin market-purge <mã> --yes` |
| Cần ngừng chia sẻ dữ liệu lấy bằng key DNSE | Đặt `SPINX_SERVER_SHARE_MARKET_DATA=false` trong `.env`, rồi `docker compose up -d`. Các máy tự quay về lấy thẳng từ DNSE |
| Đĩa đầy | `docker system prune` (xoá image cũ, không xoá volume); giảm `SPINX_BACKUP_KEEP_DAYS`; nâng ổ đĩa |
| Một báo cáo không phù hợp | Admin rút báo cáo trong app. Tác giả không chia sẻ lại được báo cáo admin đã rút |

Xem `audit_log` và các bộ số liệu bằng `psql` trong container `db`. `postgres` là superuser,
nên chỉ chạy truy vấn `select`:

```sh
docker compose exec db psql -U postgres -d spinx -c "
  select at, action, actor, object_type, object_id, ip from audit_log
  where at > now() - interval '7 days' order by at desc limit 200"
docker compose exec db psql -U postgres -d spinx -c "
  select f.document_sha256, f.extractor_version, f.fact_count, u.username, f.uploaded_at
  from fact_sets f left join users u on u.id = f.uploaded_by
  where f.uploaded_at > now() - interval '7 days' order by f.uploaded_at desc"
```

## 14. Nhúng phía máy chủ (tuỳ chọn)

Mặc định máy chủ không tự nhúng. Vector do các máy thành viên đóng góp. Muốn bật:

1. Đặt `SPINX_SERVER_EMBED_PROVIDER`:
   - `voyage`: dùng `SPINX_SERVER_VOYAGE_API_KEY` trong `.env`. **Có tính phí** theo lượng văn bản
     được nhúng.
   - `ollama`: dùng `SPINX_SERVER_OLLAMA_URL`. Cần RAM như mục 1.
2. Chạy `docker compose --profile embed up -d`. Worker sẽ điền dần vector còn thiếu.
3. Khi một model đã có nhiều vector, tạo chỉ mục HNSW cho nó:
   `docker compose run --rm migrate spinx-admin vector-index <model>`.

Key Voyage chỉ nằm trong `.env` trên VPS (quyền 600). Không đưa key vào repo hay vào tin nhắn.

## 15. Nâng cấp Postgres lên bản chính mới

Dữ liệu của một bản Postgres chính không mở được bằng bản chính khác. Nâng cấp bằng cách sao lưu
rồi khôi phục:

1. Chạy `sudo ./backup.sh`, rồi `sudo ./restore.sh drill` để chắc bản sao lưu dùng được.
2. Chạy `docker compose down`, sửa tag image `db` trong `docker-compose.yml`.
3. Giữ một bản dữ liệu cũ phòng khi cần quay lui, rồi mới xoá volume. Lệnh chép dùng lại image
   `db` cũ đã có trên máy:
   ```sh
   docker volume create spinx-team_pgdata_old
   docker run --rm -v spinx-team_pgdata:/from:ro -v spinx-team_pgdata_old:/to \
     pgvector/pgvector:<tag cũ> cp -a /from/. /to/
   docker volume rm spinx-team_pgdata
   ```
4. Chạy `docker compose up -d db` (`initdb/` tạo role và database rỗng), rồi `sudo ./restore.sh full
   <dump> /var/backups/spinx/blobs --yes`.
5. Chạy `spinx-admin check`, rồi làm lại phần kiểm tra trên hai máy thành viên ở mục 7.

## 16. Giới hạn và rủi ro đã chấp nhận

- Thành viên được tin ở mức dữ liệu: bản ghi đầu tiên thắng. Giá trị khác được ghi lại để admin
  xem, và có lệnh gỡ (mục 13).
- Tài liệu và báo cáo của người khác là dữ liệu, không phải lệnh. Agent chỉ có công cụ đọc, và mọi
  con số phải có nguồn tài liệu hoặc API.
- `GET /api/v1/meta` công khai: lộ tên máy chủ, phiên bản và tên model embedding, không lộ dữ liệu
  người dùng.
- Image được ghim theo tag, chưa theo digest.
