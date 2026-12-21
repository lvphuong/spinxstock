#!/usr/bin/env bash
# Restore the team server from a backup made by backup.sh. Run on the VPS as root, from this
# folder. Two modes:
#
#   sudo ./restore.sh drill [DUMP] [BLOBS_DIR]
#       The monthly restore drill. Restores DUMP (default: the newest under SPINX_BACKUP_DIR/db)
#       into a scratch database next to the live one, compares row counts with the live
#       database, checks that BLOBS_DIR (default: SPINX_BACKUP_DIR/blobs, if it exists) holds
#       every original file the dump knows of, then drops the scratch database. Touches nothing
#       else.
#
#   sudo ./restore.sh full DUMP BLOBS_DIR --yes
#       Rebuilds the server from a backup, e.g. on a new VPS after `cp .env.example .env` and
#       filling it in. REPLACES the database `spinx` and adds the files of BLOBS_DIR to the blobs
#       volume. Stops api and worker first, starts everything again at the end.
#
# With restic, get the files out of the repository first:
#   restic restore latest --tag spinx --target /root/spinx-restore
# then point DUMP and BLOBS_DIR at what it wrote (their original absolute paths, under
# /root/spinx-restore).
#
# Settings: backup.env as for backup.sh; for tests SPINX_COMPOSE_FILE, SPINX_DB_NAME and
# SPINX_BLOBS_DIR (where `full` puts the files; default: the spinx-team_blobs volume).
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
COMPOSE_FILE="${SPINX_COMPOSE_FILE:-docker-compose.yml}"
DB_NAME="${SPINX_DB_NAME:-spinx}"
DRILL_DB="spinx_restore_drill"
BLOB_UID=10001  # the image's `spinx` user (server/Dockerfile)
TABLES=(users device_tokens documents fact_sets facts chunk_sets chunks chunk_vectors
        document_pages price_bars foreign_trading company_profiles reports audit_log)

say() { printf '==> %s\n' "$*"; }
fail() { printf 'LỖI: %s\n' "$*" >&2; exit 1; }
compose() { docker compose -f "$COMPOSE_FILE" "$@"; }
psql_at() {  # psql_at DATABASE SQL: one value per line
  compose exec -T -e PGOPTIONS=-cclient_min_messages=warning db \
    psql -U postgres -d "$1" -v ON_ERROR_STOP=1 -At -c "$2"
}
usage() { sed -n '2,24p' "$0" | sed 's/^# \{0,1\}//'; exit 2; }

newest_dump() {
  find "$BACKUP_DIR/db" -name 'spinx-*.dump' -type f 2>/dev/null | sort | tail -n 1
}

restore_into() {  # restore_into DATABASE DUMP
  compose exec -T db pg_restore -U postgres -d "$1" --exit-on-error --no-password < "$2" \
    || fail "pg_restore thất bại (xem lỗi ở trên)"
}

# The documents whose original file the server holds, one sha256 per line.
documents_with_files() {
  psql_at "$1" "SELECT sha256 FROM documents WHERE file_uploaded_at IS NOT NULL ORDER BY 1"
}

missing_blobs() {  # missing_blobs DATABASE BLOBS_DIR: prints the missing sha256s
  local sha
  while IFS= read -r sha; do
    [[ -z "$sha" ]] && continue
    [[ -f "$2/${sha:0:2}/$sha" ]] || printf '%s\n' "$sha"
  done < <(documents_with_files "$1")
}

drill() {
  local dump="${1:-$(newest_dump)}" blobs="${2:-}"
  [[ -n "$dump" && -f "$dump" ]] || fail "không thấy bản dump (${dump:-chưa có trong $BACKUP_DIR/db})"
  if [[ -z "$blobs" && -d "$BACKUP_DIR/blobs" ]]; then blobs="$BACKUP_DIR/blobs"; fi
  say "Khôi phục thử $dump vào CSDL tạm $DRILL_DB"
  trap 'psql_at postgres "DROP DATABASE IF EXISTS $DRILL_DB WITH (FORCE)" >/dev/null || true' EXIT
  psql_at postgres "DROP DATABASE IF EXISTS $DRILL_DB WITH (FORCE)" >/dev/null
  psql_at postgres "CREATE DATABASE $DRILL_DB" >/dev/null
  restore_into "$DRILL_DB" "$dump"

  local live_rev drill_rev
  live_rev="$(psql_at "$DB_NAME" "SELECT version_num FROM alembic_version")"
  drill_rev="$(psql_at "$DRILL_DB" "SELECT version_num FROM alembic_version")"
  say "Schema: bản sao lưu $drill_rev, đang chạy $live_rev"
  printf '    bảng                bản sao lưu    đang chạy\n'  # printf pads bytes, not letters
  local table restored live empty=1
  for table in "${TABLES[@]}"; do
    restored="$(psql_at "$DRILL_DB" "SELECT count(*) FROM $table")"
    live="$(psql_at "$DB_NAME" "SELECT count(*) FROM $table" 2>/dev/null || echo '-')"
    printf '    %-18s %12s %12s\n' "$table" "$restored" "$live"
    [[ "$table" == users && "$restored" -gt 0 ]] && empty=0
  done
  [[ "$empty" == 0 ]] || fail "bản sao lưu không có tài khoản nào: có đúng CSDL không?"

  if [[ -n "$blobs" ]]; then
    local missing total
    total="$(documents_with_files "$DRILL_DB" | grep -c . || true)"
    missing="$(missing_blobs "$DRILL_DB" "$blobs")"
    if [[ -n "$missing" ]]; then
      printf '%s\n' "$missing" | head -n 10 >&2
      fail "$(grep -c . <<<"$missing") trong $total file gốc không có trong $blobs"
    fi
    say "File gốc: đủ $total file trong $blobs"
  else
    say "File gốc: không kiểm (cho BLOBS_DIR, hoặc khôi phục từ restic trước)"
  fi
  say "Khôi phục thử thành công. CSDL tạm sẽ được xoá."
}

full() {
  local dump="${1:-}" blobs="${2:-}" confirm="${3:-}"
  [[ -f "$dump" ]] || fail "không thấy bản dump: ${dump:-(chưa cho)}"
  [[ -d "$blobs" ]] || fail "không thấy thư mục file gốc: ${blobs:-(chưa cho)}"
  [[ "$confirm" == --yes ]] || fail "lệnh này THAY THẾ CSDL $DB_NAME: thêm --yes nếu chắc chắn"

  say "Dừng api và worker, chạy db"
  compose stop api worker >/dev/null 2>&1 || true
  compose up -d --wait db
  say "Tạo lại CSDL $DB_NAME (như initdb/10-spinx.sh)"
  psql_at postgres "DROP DATABASE IF EXISTS $DB_NAME WITH (FORCE)" >/dev/null
  psql_at postgres "CREATE DATABASE $DB_NAME OWNER spinx_owner" >/dev/null
  psql_at postgres "REVOKE ALL ON DATABASE $DB_NAME FROM PUBLIC" >/dev/null
  psql_at postgres "GRANT CONNECT ON DATABASE $DB_NAME TO spinx_app" >/dev/null
  say "pg_restore $dump"
  restore_into "$DB_NAME" "$dump"

  local target
  if [[ -n "${SPINX_BLOBS_DIR:-}" ]]; then
    target="$SPINX_BLOBS_DIR"
  else
    docker volume create spinx-team_blobs >/dev/null
    target="$(docker volume inspect --format '{{ .Mountpoint }}' spinx-team_blobs)"
  fi
  say "Chép file gốc từ $blobs vào $target"
  mkdir -p "$target"
  (cd "$blobs" && find . -type f -not -path './.tmp/*' -print0 \
    | while IFS= read -r -d '' file; do
        mkdir -p "$target/$(dirname "$file")"
        cp -p "$file" "$target/$file"
      done)
  if [[ "$(id -u)" == 0 ]]; then chown -R "$BLOB_UID:$BLOB_UID" "$target"; fi
  local missing
  missing="$(missing_blobs "$DB_NAME" "$target")"
  [[ -z "$missing" ]] || fail "thiếu $(grep -c . <<<"$missing") file gốc sau khi chép (vd. ${missing%%$'\n'*})"

  if [[ -z "${SPINX_BLOBS_DIR:-}" ]]; then
    say "Chạy lại toàn bộ (migrate đưa schema lên bản mới nhất nếu cần)"
    compose up -d --wait
    compose exec -T api spinx-admin verify-blobs
    compose exec -T api spinx-admin stats
  fi
  say "Khôi phục xong."
}

case "${1:-}" in
  drill) shift; drill "$@" ;;
  full) shift; full "$@" ;;
  *) usage ;;
esac
