#!/usr/bin/env bash
# Back up the team server: the database (pg_dump, custom format) and the original document
# files (the `blobs` volume). Run on the VPS as root, from this folder; a systemd timer runs it
# daily (docs/team-server-deploy.md, "Sao lưu").
#
#   sudo ./backup.sh
#
# Settings come from the environment, or from backup.env next to this script (chmod 600; see
# backup.env.example):
#   SPINX_BACKUP_DIR        where dumps are kept on this host        (default /var/backups/spinx)
#   SPINX_BACKUP_KEEP_DAYS  days of dumps kept on this host          (default 7)
#   RESTIC_REPOSITORY       offsite restic repository; with RESTIC_PASSWORD_FILE (or
#                           RESTIC_PASSWORD) and the repository's own credentials. Unset: the
#                           files are copied under SPINX_BACKUP_DIR only, which does not survive
#                           the loss of this VPS.
#   SPINX_BACKUP_KEEP_OFFSITE_DAYS  daily snapshots kept offsite     (default 30)
# For tests on another machine:
#   SPINX_COMPOSE_FILE (default docker-compose.yml), SPINX_DB_NAME (default spinx),
#   SPINX_BLOBS_DIR (default: the mount point of the spinx-team_blobs volume).
set -euo pipefail
umask 077

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$HERE"
if [[ -f backup.env ]]; then
  set -a
  # shellcheck source=/dev/null
  . ./backup.env
  set +a
fi

BACKUP_DIR="${SPINX_BACKUP_DIR:-/var/backups/spinx}"
KEEP_DAYS="${SPINX_BACKUP_KEEP_DAYS:-7}"
KEEP_OFFSITE_DAYS="${SPINX_BACKUP_KEEP_OFFSITE_DAYS:-30}"
COMPOSE_FILE="${SPINX_COMPOSE_FILE:-docker-compose.yml}"
DB_NAME="${SPINX_DB_NAME:-spinx}"

say() { printf '==> %s\n' "$*"; }
fail() { printf 'LỖI: %s\n' "$*" >&2; exit 1; }
compose() { docker compose -f "$COMPOSE_FILE" "$@"; }

blobs_dir() {
  if [[ -n "${SPINX_BLOBS_DIR:-}" ]]; then
    printf '%s\n' "$SPINX_BLOBS_DIR"
  else
    docker volume inspect --format '{{ .Mountpoint }}' spinx-team_blobs
  fi
}

mkdir -p "$BACKUP_DIR/db"
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
dump="$BACKUP_DIR/db/spinx-$stamp.dump"

say "CSDL: pg_dump $DB_NAME"
compose exec -T db pg_dump -U postgres -d "$DB_NAME" --format=custom > "$dump.part" \
  || { rm -f "$dump.part"; fail "pg_dump không chạy được (db có đang chạy không?)"; }
listing="$(compose exec -T db pg_restore --list < "$dump.part")" \
  || { rm -f "$dump.part"; fail "bản dump vừa tạo không đọc lại được"; }
grep -q 'TABLE DATA public alembic_version' <<<"$listing" \
  || { rm -f "$dump.part"; fail "bản dump thiếu bảng alembic_version: không phải CSDL spinx?"; }
mv "$dump.part" "$dump"
say "    $(du -h "$dump" | cut -f1)  $dump"

blobs="$(blobs_dir)"
[[ -d "$blobs" ]] || fail "không thấy thư mục file gốc: $blobs"
count="$(find "$blobs" -type f -not -path '*/.tmp/*' | wc -l | tr -d ' ')"
say "File gốc: $count file trong $blobs"

if [[ -n "${RESTIC_REPOSITORY:-}" ]]; then
  command -v restic >/dev/null || fail "chưa cài restic (sudo apt install restic)"
  say "Đẩy lên kho restic (mã hoá): $RESTIC_REPOSITORY"
  restic backup --quiet --tag spinx --exclude "$blobs/.tmp" "$dump" "$blobs"
  restic forget --quiet --tag spinx --keep-daily "$KEEP_OFFSITE_DAYS" --keep-weekly 8 --prune
  if [[ "$(date -u +%u)" == 7 ]]; then  # Sundays: also read back a sample of the stored data
    restic check --read-data-subset=5%
  fi
else
  say "Chép file gốc vào $BACKUP_DIR/blobs (file gốc không bao giờ đổi: chỉ chép file mới)"
  mkdir -p "$BACKUP_DIR/blobs"
  if command -v rsync >/dev/null; then
    rsync -a --exclude=.tmp/ "$blobs/" "$BACKUP_DIR/blobs/"
  else
    (cd "$blobs" && find . -type f -not -path './.tmp/*' -print0 \
      | while IFS= read -r -d '' file; do
          [[ -e "$BACKUP_DIR/blobs/$file" ]] && continue
          mkdir -p "$BACKUP_DIR/blobs/$(dirname "$file")"
          cp -p "$file" "$BACKUP_DIR/blobs/$file"
        done)
  fi
  printf 'CẢNH BÁO: chưa đặt RESTIC_REPOSITORY. Bản sao lưu chỉ nằm trên máy này; mất máy là mất cả.\n' >&2
fi

say "Xoá dump cũ hơn $KEEP_DAYS ngày trong $BACKUP_DIR/db"
find "$BACKUP_DIR/db" -name 'spinx-*.dump' -type f -mtime +"$KEEP_DAYS" -print -delete
say "Xong: $dump"
