"""Smoke test of the PyInstaller sidecar on a real statement, OCR included.

    $env:SPINX_SIDECAR_EXE = "D:/.../backend-python/dist/spinx-backend/spinx-backend.exe"
    uv run pytest tests/test_packaged_sidecar.py tests/test_sidecar_process.py

Skipped unless ``SPINX_SIDECAR_EXE`` is set and the HPG Q3/2026 sample is present. The sample's
cached OCR pages are copied into the sidecar's data folder EXCEPT the two balance-sheet pages, so
the frozen build must really run PyMuPDF rendering + RapidOCR/onnxruntime on them, and the
statement it reads must still pass the accounting identities.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from spinx_backend.contracts.system import READY_PREFIX, Handshake
from tests.test_sidecar_process import TOKEN, sidecar_command

SAMPLES = Path(__file__).resolve().parents[2] / "samples"
PDF = SAMPLES / "bctc" / "HPG" / "2026Q3" / "HPG_Baocaotaichinh_Q3_2026_Hopnhat.pdf"
OCR_PAGES = ("p0002.", "p0003.", "p0004.")  # balance sheet: not cached, OCR'd for real

pytestmark = pytest.mark.skipif(
    not os.environ.get("SPINX_SIDECAR_EXE") or not PDF.is_file(),
    reason="set SPINX_SIDECAR_EXE (packaged sidecar) and fetch the samples",
)


def _seed_ocr_cache(data_dir: Path) -> str:
    digest = hashlib.sha256(PDF.read_bytes()).hexdigest()
    source = SAMPLES / ".ocr-cache" / digest
    target = data_dir / "documents" / ".ocr-cache" / digest
    target.mkdir(parents=True)
    for page in source.iterdir():
        if not page.name.startswith(OCR_PAGES):
            shutil.copy2(page, target / page.name)
    return digest


def _events(client: httpx.Client, task_id: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    with client.stream("GET", f"/v1/runs/{task_id}/events", timeout=600) as response:
        for line in response.iter_lines():
            if line.startswith("data:"):
                event = json.loads(line[5:])
                events.append(event)
                if event["payload"]["type"] in ("run.completed", "run.failed", "run.cancelled"):
                    break
    return events


def test_packaged_sidecar_ingests_a_scanned_statement(tmp_path: Path) -> None:
    digest = _seed_ocr_cache(tmp_path)
    proc = subprocess.Popen(
        sidecar_command(),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    try:
        assert proc.stdin is not None
        assert proc.stdout is not None
        boot = {"protocol": 1, "auth_token": TOKEN, "data_dir": str(tmp_path)}
        proc.stdin.write((json.dumps(boot) + "\n").encode())
        proc.stdin.flush()
        deadline = time.monotonic() + 60
        handshake: Handshake | None = None
        while handshake is None and time.monotonic() < deadline:
            line = proc.stdout.readline().decode()
            if not line:
                break
            if line.startswith(READY_PREFIX):
                handshake = Handshake.model_validate_json(line[len(READY_PREFIX) :])
        assert handshake is not None, "packaged sidecar never printed SPINX_READY"
        assert handshake.version != "0.0.0"  # package metadata was bundled

        headers = {"Authorization": f"Bearer {TOKEN}", "X-Spinx-Protocol": "1"}
        with httpx.Client(
            base_url=f"http://127.0.0.1:{handshake.port}", headers=headers, timeout=30
        ) as client:
            started = client.post("/v1/documents", json={"path": str(PDF), "ticker": "HPG"})
            assert started.status_code == 202, started.text
            events = _events(client, started.json()["task_id"])
            assert events[-1]["payload"]["type"] == "run.completed", events[-1]

            # the two pages left out of the cache were OCR'd by the frozen engine
            cache = tmp_path / "documents" / ".ocr-cache" / digest
            assert all(any(cache.glob(f"{p}*.json")) for p in OCR_PAGES)

            documents = client.get("/v1/documents", params={"ticker": "HPG"}).json()
            assert len(documents) == 1
            doc_id = documents[0]["meta"]["id"]
            assert documents[0]["meta"]["period"] == "20269M"
            detail = client.get(f"/v1/documents/{doc_id}").json()
            facts = detail["facts"]
            assert not [f for f in facts if f["status"] == "conflict"]
            total_assets = [
                f
                for f in facts
                if f["line_item"]["canonical_code"] == "BS.TOTAL_ASSETS" and f["period"] == "2026Q3"
            ]
            assert total_assets
            assert total_assets[0]["status"] == "verified"
            assert total_assets[0]["sources"][0]["page"] in (2, 3, 4)
            from_ocr = [
                f
                for f in facts
                if f["status"] == "verified" and f["sources"][0].get("page") in (2, 3, 4)
            ]
            assert len(from_ocr) >= 40

            page = client.get(f"/v1/documents/{doc_id}/pages/2")
            assert page.status_code == 200
            assert page.headers["content-type"] == "image/png"
            assert page.content[:8] == b"\x89PNG\r\n\x1a\n"

            assert client.post("/v1/shutdown").status_code == 202
        assert proc.wait(timeout=20) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
