#!/bin/sh
# Build bản phát hành spinxstock cho macOS: sidecar Python (PyInstaller) + app Tauri + DMG.
#
#   ./scripts/build-release.sh [--skip-sidecar] [--skip-smoke-test] [--no-bundle]
#
# Tương ứng scripts/build-release.ps1 trên Windows:
#   1. kiểm tra số phiên bản khớp nhau;
#   2. đóng gói sidecar vào backend-python/dist/spinx-backend/ (PyInstaller, một thư mục);
#   3. kiểm thử nhanh sidecar đã đóng gói;
#   4. build spinxstock.app (ký ad-hoc) với tauri.release.conf.json, rồi đóng DMG;
#   5. in đường dẫn, dung lượng và SHA-256.
# Bản build chạy trên kiến trúc của máy build (Apple silicon -> aarch64, Intel -> x64): sidecar
# PyInstaller không gộp được thành bản universal vì onnxruntime/OpenCV không có wheel universal2.
set -eu
ROOT=$(cd "$(dirname "$0")/.." && pwd)
BACKEND="$ROOT/backend-python"
FRONTEND="$ROOT/frontend-rust"
TAURI_DIR="$FRONTEND/src-tauri"
SIDECAR=1 SMOKE=1 BUNDLE=1
while [ $# -gt 0 ]; do
  case "$1" in
    --skip-sidecar) SIDECAR=0 ;;     # dùng lại backend-python/dist/spinx-backend đã có
    --skip-smoke-test) SMOKE=0 ;;    # bỏ bước 3
    --no-bundle) BUNDLE=0 ;;         # chỉ build binary (target/release), không tạo .app/DMG
    -h|--help) sed -n '2,13p' "$0"; exit 0 ;;
    *) echo "Tham số lạ: $1" >&2; exit 2 ;;
  esac
  shift
done
[ "$(uname -s)" = Darwin ] || { echo "Script này chỉ chạy trên macOS; Windows dùng build-release.ps1." >&2; exit 2; }
step() { printf '\n==> %s\n' "$*"; }
fail() { echo "Lỗi: $*" >&2; exit 1; }

# 1. Phiên bản
step "Kiểm tra phiên bản"
VERSION=$(cd "$ROOT" && uv run --no-project python scripts/version.py check) || fail "Số phiên bản không khớp nhau"
case "$(uname -m)" in
  arm64) ARCH=aarch64 ;;
  x86_64) ARCH=x64 ;;
  *) fail "Kiến trúc lạ: $(uname -m)" ;;
esac

# 2. Sidecar
SIDECAR_EXE="$BACKEND/dist/spinx-backend/spinx-backend"
if [ "$SIDECAR" = 1 ]; then
  step "Đóng gói sidecar Python (PyInstaller)"
  cd "$BACKEND"
  # Spec cần sẵn 3 model OCR trong thư mục của rapidocr. RapidOCR chỉ tải một model khi dùng nó
  # lần đầu, nên nạp hẳn cả ba với đúng cấu hình của app (đã có thì không tải lại).
  uv run --group package python -c "
from spinx_backend.documents.ocr import RapidOcrEngine
ocr = RapidOcrEngine()._load()
for load in (ocr._load_det_model, ocr._load_cls_model, ocr._load_rec_model):
    load()
"
  uv run --group package pyinstaller packaging/spinx-backend.spec --noconfirm \
    --distpath dist --workpath build/pyinstaller --log-level WARN
fi
[ -x "$SIDECAR_EXE" ] || fail "Chưa có sidecar đóng gói: $SIDECAR_EXE"

# 3. Kiểm thử nhanh sidecar đóng gói
if [ "$SMOKE" = 1 ]; then
  step "Kiểm thử sidecar đóng gói"
  cd "$BACKEND"
  SPINX_SIDECAR_EXE="$SIDECAR_EXE" uv run pytest tests/test_sidecar_process.py tests/test_packaged_sidecar.py -q
fi

# 4. App Tauri
# Không để đường dẫn của máy build lọt vào binary: nếu không remap, vị trí panic của các crate trong
# ~/.cargo/registry chứa tên đăng nhập. CARGO_ENCODED_RUSTFLAGS phân tách bằng \x1f để đường dẫn
# có dấu cách vẫn đúng. Khi nhiều prefix cùng khớp, prefix ghi sau thắng.
step "Build app Tauri"
US=$(printf '\037')
cd "$FRONTEND"
if [ "$BUNDLE" = 1 ]; then BUNDLE_ARGS="--bundles app"; else BUNDLE_ARGS="--no-bundle"; fi
# shellcheck disable=SC2086 # BUNDLE_ARGS là hai từ có chủ ý
CARGO_ENCODED_RUSTFLAGS="--remap-path-prefix=$HOME=~$US--remap-path-prefix=$ROOT=spinxstock" \
  pnpm tauri build --config src-tauri/tauri.release.conf.json $BUNDLE_ARGS
BIN="$TAURI_DIR/target/release/spinxstock"
USER_NAME=$(basename "$HOME")
LEAKS=$(LC_ALL=C grep -a -o -i -F -- "$USER_NAME" "$BIN" | wc -l | tr -d ' ')
[ "$LEAKS" = 0 ] || fail "spinxstock vẫn chứa tên người dùng '$USER_NAME' ($LEAKS chỗ)"

ARTIFACTS="$BIN"
if [ "$BUNDLE" = 1 ]; then
  APP="$TAURI_DIR/target/release/bundle/macos/spinxstock.app"
  [ -d "$APP/Contents/Resources/sidecar" ] || fail "spinxstock.app thiếu sidecar trong Contents/Resources"
  codesign --verify --strict "$APP" || fail "Chữ ký ad-hoc của spinxstock.app không hợp lệ"
  BUNDLED=$(/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' "$APP/Contents/Info.plist")
  [ "$BUNDLED" = "$VERSION" ] || fail "spinxstock.app mang phiên bản $BUNDLED, cần $VERSION"
  # macOS tối thiểu khai báo (tauri.release.conf.json) không được thấp hơn mức mà thư viện nào
  # trong sidecar đòi: wheel OpenCV mang theo dylib build cho macOS mới.
  DECLARED=$(/usr/libexec/PlistBuddy -c 'Print :LSMinimumSystemVersion' "$APP/Contents/Info.plist")
  NEEDED=$(find "$APP/Contents" -type f \( -name '*.so' -o -name '*.dylib' -o -perm -u+x \) -print0 \
    | xargs -0 otool -l 2>/dev/null | awk '/LC_BUILD_VERSION/{b=1} b && $1 == "minos" {print $2; b=0}' \
    | sort -V | tail -1)
  [ "$(printf '%s\n%s\n' "$DECLARED" "${NEEDED:-0}" | sort -V | tail -1)" = "$DECLARED" ] \
    || fail "Có thư viện trong app cần macOS $NEEDED, nhưng app khai báo tối thiểu $DECLARED: sửa minimumSystemVersion trong tauri.release.conf.json"
  echo "macOS tối thiểu: $DECLARED (thư viện cần cao nhất: ${NEEDED:-?})"

  # DMG dựng bằng hdiutil thay cho bundler DMG của Tauri: bundler đó điều khiển Finder qua
  # AppleScript để xếp cửa sổ, cần phiên đăng nhập có giao diện và quyền Automation.
  step "Đóng DMG"
  DMG_DIR="$TAURI_DIR/target/release/bundle/dmg"
  DMG="$DMG_DIR/spinxstock_${VERSION}_${ARCH}.dmg"
  mkdir -p "$DMG_DIR"
  STAGE=$(mktemp -d)
  trap 'rm -rf "$STAGE"' EXIT
  ditto "$APP" "$STAGE/spinxstock.app"
  ln -s /Applications "$STAGE/Applications"
  hdiutil create -quiet -volname spinxstock -srcfolder "$STAGE" -ov -format UDZO "$DMG"
  ARTIFACTS="$ARTIFACTS
$DMG"
fi

# 5. Kết quả
step "spinxstock $VERSION ($ARCH)"
echo "$ARTIFACTS" | while IFS= read -r file; do
  size=$(du -k "$file" | cut -f1)
  hash=$(shasum -a 256 "$file" | cut -d' ' -f1)
  printf '    %8s MB  %s\n                 sha256 %s\n' "$(echo "scale=1; $size / 1024" | bc)" "$file" "$hash"
done
