"""Dev tool: OCR sample PDFs into a page cache so the parser can be iterated on quickly.

    uv run python -m spinx_backend.tools.ocr_samples ../samples/bctc --cache ../samples/.ocr-cache
"""

from __future__ import annotations

import argparse
import hashlib
import sys
import time
from pathlib import Path

from spinx_backend.documents.ocr import RapidOcrEngine
from spinx_backend.documents.pdf import DirPageCache, read_pdf_pages
from spinx_backend.platform_tweaks import disable_power_throttling


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--models", type=Path, default=None)
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    disable_power_throttling()
    engine = RapidOcrEngine(model_dir=args.models)
    cache = DirPageCache(args.cache)
    for pdf in sorted(args.root.rglob("*.pdf")):
        start = time.monotonic()
        doc_id = sha256_file(pdf)
        pages = read_pdf_pages(pdf, doc_id=doc_id, ocr=engine, cache=cache)
        qualities: dict[str, int] = {}
        for p in pages:
            qualities[p.quality.value] = qualities.get(p.quality.value, 0) + 1
        elapsed = time.monotonic() - start
        print(f"{pdf.name}: {len(pages)} pages, {qualities}, {elapsed:.0f}s, id={doc_id[:12]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
