#!/bin/sh
# Build bản macOS trên máy Mac này và phát hành lên repo spinxstock-releases.
#
#   ./scripts/release.sh 0.2.0 [--notes notes.md] [--dry-run] [--skip-tests]
#
# Bản Windows build trên máy Windows bằng scripts/release.ps1 và thêm vào cùng bản phát hành.
# Bên nào chạy trước thì tạo bản phát hành; cả hai cùng cập nhật SHA256SUMS.txt của nó.
# Cần: GitHub CLI đã đăng nhập (gh auth login), uv, pnpm, Rust, Xcode Command Line Tools.
set -eu

REPO="${SPINXSTOCK_RELEASE_REPO:-lvphuong/spinxstock-releases}"
VERSION="" NOTES="" DRY=0 TESTS=1
while [ $# -gt 0 ]; do
  case "$1" in
    --notes) [ $# -ge 2 ] || { echo "--notes cần tên tệp." >&2; exit 2; }; NOTES="$2"; shift 2 ;;
    --dry-run) DRY=1; shift ;;
    --skip-tests) TESTS=0; shift ;;
    -h|--help) sed -n '2,8p' "$0"; exit 0 ;;
    *) [ -z "$VERSION" ] || { echo "Thừa tham số: $1" >&2; exit 2; }; VERSION="$1"; shift ;;
  esac
done
VERSION="${VERSION#v}"
echo "$VERSION" | grep -Eq '^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$' \
  || { echo "Dùng: $0 X.Y.Z [--notes tệp.md] [--dry-run] [--skip-tests]" >&2; exit 2; }
TAG="v$VERSION"
step() { printf '\n==> %s\n' "$*"; }
fail() { echo "Lỗi: $*" >&2; exit 1; }
# Đường dẫn tương đối của --notes tính từ chỗ gọi script, nên đổi thành tuyệt đối trước khi cd.
if [ -n "$NOTES" ]; then
  [ -f "$NOTES" ] || fail "Không có tệp ghi chú $NOTES."
  NOTES="$(cd "$(dirname "$NOTES")" && pwd)/$(basename "$NOTES")"
fi
cd "$(dirname "$0")/.."

step "Kiểm tra điều kiện"
[ "$(uname -s)" = Darwin ] || fail "Script này build bản macOS; trên Windows dùng scripts/release.ps1."
for tool in gh uv pnpm cargo; do command -v "$tool" >/dev/null || fail "Thiếu $tool trong PATH."; done
gh auth status >/dev/null 2>&1 || fail "Chưa đăng nhập gh. Chạy: gh auth login"
gh repo view "$REPO" >/dev/null 2>&1 || fail "Không truy cập được repo $REPO."
[ -n "$(git status --porcelain)" ] && echo "Lưu ý: còn thay đổi chưa commit; bản phát hành build từ working tree hiện tại."

# A newer published version must not be shadowed. The same version may be rebuilt to add or replace macOS.
LATEST=$(gh release view --repo "$REPO" --json tagName -q .tagName 2>/dev/null || true)
if [ -n "$LATEST" ]; then
  newest=$(printf '%s\n%s\n' "${LATEST#v}" "$VERSION" | sort -t. -k1,1n -k2,2n -k3,3n | tail -1)
  [ "$newest" = "$VERSION" ] || fail "Đã phát hành $LATEST, mới hơn $VERSION."
  echo "Bản mới nhất đang phát hành: $LATEST"
else
  echo "Chưa có bản phát hành nào trên $REPO."
fi

step "Đặt phiên bản $VERSION"
uv run --no-project python scripts/version.py set "$VERSION"
(cd backend-python && uv lock --quiet)
(cd frontend-rust/src-tauri && { cargo update --workspace --offline >/dev/null 2>&1 || cargo update --workspace >/dev/null; })
# openapi.json ghi phiên bản của sidecar ở info.version; test_contracts đòi nó khớp.
(cd backend-python && uv run --quiet python -m spinx_backend.tools.export_schema >/dev/null)
[ -z "$(git status --porcelain -- backend-python/pyproject.toml frontend-rust contracts)" ] \
  || echo "Nhớ commit thay đổi phiên bản (pyproject.toml, uv.lock, Cargo.toml, Cargo.lock, tauri.conf.json, package.json, openapi.json)."

step "Cài dependency"
(cd backend-python && uv sync --group package --quiet)
(cd frontend-rust && pnpm install --frozen-lockfile --silent)

if [ "$TESTS" = 1 ]; then
  step "Kiểm thử"
  (cd backend-python && uv run pytest -q)
  (cd frontend-rust/src-tauri && cargo test --quiet)
  (cd frontend-rust && pnpm test)
fi

step "Build macOS"
./scripts/build-release.sh

case "$(uname -m)" in arm64) ARCH=aarch64 ;; *) ARCH=x64 ;; esac
NAME="spinxstock_${VERSION}_${ARCH}.dmg"
DMG="frontend-rust/src-tauri/target/release/bundle/dmg/$NAME"
[ -f "$DMG" ] || fail "Không thấy $DMG."
OUT="dist/release/$TAG"
rm -rf "$OUT" && mkdir -p "$OUT"
cp "$DMG" "$OUT/"

step "Cập nhật SHA256SUMS.txt"
# Giữ dòng của bản Windows nếu nó đã được phát hành trước cho phiên bản này.
gh release download "$TAG" --repo "$REPO" --pattern SHA256SUMS.txt --dir "$OUT" >/dev/null 2>&1 || true
touch "$OUT/SHA256SUMS.txt"
{
  awk -v f="$NAME" 'NF == 2 && $2 != f' "$OUT/SHA256SUMS.txt"
  (cd "$OUT" && shasum -a 256 "$NAME")
} | sort -k2 > "$OUT/SHA256SUMS.new"
mv "$OUT/SHA256SUMS.new" "$OUT/SHA256SUMS.txt"
(cd "$OUT" && shasum -a 256 -c --ignore-missing SHA256SUMS.txt)
cat "$OUT/SHA256SUMS.txt"

if [ "$DRY" = 1 ]; then
  step "Chạy thử xong, không tải lên"
  ls -lh "$OUT"
  exit 0
fi

step "Tải lên $REPO $TAG"
if ! gh release view "$TAG" --repo "$REPO" >/dev/null 2>&1; then
  if [ -n "$NOTES" ]; then
    gh release create "$TAG" --repo "$REPO" --title "spinxstock $VERSION" --notes-file "$NOTES" --latest
  else
    gh release create "$TAG" --repo "$REPO" --title "spinxstock $VERSION" --notes "spinxstock $VERSION" --latest
  fi
elif [ -n "$NOTES" ]; then
  gh release edit "$TAG" --repo "$REPO" --notes-file "$NOTES"
fi
gh release upload "$TAG" --repo "$REPO" --clobber "$OUT/$NAME" "$OUT/SHA256SUMS.txt"
gh release edit "$TAG" --repo "$REPO" --latest >/dev/null
echo "Đã phát hành macOS $VERSION: https://github.com/$REPO/releases/tag/$TAG"
echo "Bản Windows: chạy scripts\\release.ps1 $VERSION trên máy Windows."
