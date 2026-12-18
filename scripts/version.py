"""Số phiên bản của spinxstock, ghi ở bốn chỗ phải luôn khớp nhau.

    uv run --no-project python scripts/version.py check        # in từng chỗ; stdout: phiên bản chung
    uv run --no-project python scripts/version.py set 0.2.0    # đặt cả bốn chỗ

Dùng chung cho scripts/release.sh (macOS) và scripts/release.ps1 (Windows), để hai bên sửa
cùng một danh sách tệp theo cùng một cách (UTF-8, giữ nguyên kiểu xuống dòng và BOM nếu có).
Lockfile (uv.lock, Cargo.lock) và contracts/schema/openapi.json (ghi phiên bản ở info.version) do
script phát hành cập nhật sau đó.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOML_VERSION = re.compile(r'(?m)^version = "([^"]*)"')
JSON_VERSION = re.compile(r'"version": "([^"]*)"')  # khoá đầu tiên là khoá cấp cao nhất
FILES = {
    "backend-python/pyproject.toml": TOML_VERSION,
    "frontend-rust/src-tauri/Cargo.toml": TOML_VERSION,
    "frontend-rust/src-tauri/tauri.conf.json": JSON_VERSION,
    "frontend-rust/package.json": JSON_VERSION,
}
SEMVER = re.compile(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)")


def read(path: Path) -> str:
    with path.open(encoding="utf-8", newline="") as f:
        return f.read()


def current(name: str) -> str:
    match = FILES[name].search(read(ROOT / name))
    if not match:
        raise SystemExit(f"Không đọc được phiên bản trong {name}")
    return match.group(1)


def check() -> int:
    versions = {name: current(name) for name in FILES}
    for name, version in versions.items():
        print(f"    {name:<40} {version}", file=sys.stderr)
    if len(set(versions.values())) != 1:
        print("Số phiên bản không khớp nhau", file=sys.stderr)
        return 1
    print(next(iter(versions.values())))
    return 0


def set_all(version: str) -> int:
    if not SEMVER.fullmatch(version):
        raise SystemExit(f"Phiên bản cần dạng X.Y.Z: {version}")
    for name, pattern in FILES.items():
        path = ROOT / name
        text = read(path)
        match = pattern.search(text)
        if not match:
            raise SystemExit(f"Không đọc được phiên bản trong {name}")
        if match.group(1) == version:
            continue
        start, end = match.span(1)
        with path.open("w", encoding="utf-8", newline="") as f:
            f.write(text[:start] + version + text[end:])
        print(f"    {name:<40} {match.group(1)} -> {version}")
    return 0


def main(argv: list[str]) -> int:
    if argv == ["check"]:
        return check()
    if len(argv) == 2 and argv[0] == "set":
        return set_all(argv[1].removeprefix("v"))
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
