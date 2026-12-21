"""End-to-end check of the deployment stack on this machine: builds the image, starts api and
PostgreSQL with the real init script and roles, and talks to the API on its loopback port the way
the host's nginx does (nginx itself, and HTTPS, are the host's; see nginx-spinx-server.conf).

    cd server
    uv run python deploy/smoke_test.py          # tears the stack down afterwards
    uv run python deploy/smoke_test.py --keep   # leaves it running (project "spinx-smoke")

Uses port 18740 (--port). Passwords are random per run; nothing is written to disk.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import subprocess
import sys
import time
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx

from spinx_contracts.common import ApiSource, DocumentSource, Exchange
from spinx_contracts.market import CompanyProfile, PriceBarEOD, last_final_session
from spinx_contracts.report import Citation, GroundingCheck, Report, ReportSection
from spinx_contracts.team import (
    CLIENT_VERSION_HEADER,
    PROTOCOL_HEADER,
    LoginResponse,
    MarketBarsDownload,
    MarketUploadResult,
    ProfileDownload,
    ReportShare,
    TeamDocument,
    TeamReportDownload,
    TeamReportList,
    TeamSearchResult,
    TeamServerInfo,
    TeamSession,
)

DEPLOY = Path(__file__).resolve().parent
PROJECT = "spinx-smoke"
HEADERS = {PROTOCOL_HEADER: "1", CLIENT_VERSION_HEADER: "0.1.0"}
CLIENT_IP = "203.0.113.9"
FORGED_IP = "198.51.100.7"
PDF = b"%PDF-1.7\n" + secrets.token_bytes(2048) + b"\n%%EOF\n"


def compose_run(*args: str, input_text: str | None = None) -> subprocess.CompletedProcess[str]:
    command = ["docker", "compose", "-p", PROJECT, "-f", str(DEPLOY / "docker-compose.yml"), *args]
    return subprocess.run(
        command, input=input_text, capture_output=True, text=True, encoding="utf-8", check=False
    )


def compose(*args: str, input_text: str | None = None, check: bool = True) -> str:
    result = compose_run(*args, input_text=input_text)
    if check and result.returncode != 0:
        raise SystemExit(f"FAILED: {' '.join(args)}\n{result.stdout}\n{result.stderr}")
    return result.stdout


def step(message: str) -> None:
    print(f"==> {message}", flush=True)


def expect(condition: bool, message: str) -> None:
    if not condition:
        raise SystemExit(f"FAILED: {message}")
    print(f"    ok: {message}", flush=True)


def wait_for(client: httpx.Client, url: str, timeout_s: float = 90) -> None:
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            if client.get(url).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        if time.monotonic() > deadline:
            raise SystemExit(f"FAILED: {url} did not answer in {timeout_s:.0f} s")
        time.sleep(1)


def bar(day: date, close: str) -> dict[str, Any]:
    fetched = datetime.now(UTC)
    source = ApiSource(provider="dnse", dataset="price/ohlc", upstream="KRX", fetched_at=fetched)
    value = Decimal(close)
    return PriceBarEOD(
        ticker="SMK", date=day, open=value, high=value, low=value, close=value,
        volume=1_000, adjusted=None, sources=[source],
    ).model_dump(mode="json")  # fmt: skip


def report(report_id: str, document_sha: str) -> dict[str, Any]:
    """A shared report citing page 1 of one document, as the share route takes it."""
    body = Report(
        id=report_id,
        ticker="SMK",
        title="SMK: sức khoẻ tài chính",
        created_at=datetime.now(UTC),
        provider="anthropic",
        model="claude-opus-5-5",
        facts=ReportSection(markdown="Tổng tài sản [^c1]."),
        analysis=ReportSection(markdown="Ổn định."),
        risks_disclaimer=ReportSection(markdown="Không phải khuyến nghị đầu tư."),
        citations=[
            Citation(
                id="c1",
                source=DocumentSource(document_id=document_sha, file_name="SMK_2025Q3.pdf", page=1),
            ),
        ],
        grounding=GroundingCheck(checked_numbers=1, passed=True),
        question="Sức khoẻ tài chính?",
    )
    return ReportShare(report=body).model_dump(mode="json")


def nginx(ip: str = CLIENT_IP) -> dict[str, str]:
    """What nginx-spinx-server.conf adds to every proxied request."""
    return {"X-Forwarded-For": ip, "X-Forwarded-Proto": "https"}


def run_checks(base: str, port: int) -> None:
    user_password = secrets.token_hex(16)
    published = compose("port", "api", "8000").strip()
    expect(published == f"127.0.0.1:{port}", f"API published on loopback only ({published})")
    with httpx.Client(base_url=base, headers=HEADERS, timeout=10) as client:
        wait_for(client, "/api/v1/meta")

        step("public surface")
        meta = client.get("/api/v1/meta", headers=nginx())
        info = TeamServerInfo.model_validate(meta.json())
        expect(info.protocol == 1 and info.min_client_version == "0.1.0", "GET /meta")
        expect(info.limits.max_bulk_mb == 64, "limits announced")
        expect(info.features.search and info.features.embedding_model is None, "search, no model")
        expect("server" not in meta.headers, "no Server header")
        expect(meta.headers.get(PROTOCOL_HEADER) == "1", "protocol header")
        for path in ("/docs", "/openapi.json"):
            expect(client.get(path).status_code == 404, f"{path} is off")
        big = client.post("/api/v1/auth/login", content=b"x" * (6 * 1024 * 1024))
        expect(big.status_code == 413, "6 MB body refused by the API")

        step("account from the admin CLI, then sign in")
        compose(
            "exec", "-T", "api", "spinx-admin", "create-user", "smoke", "--password-stdin",
            input_text=user_password + "\n",
        )  # fmt: skip
        login = client.post(
            "/api/v1/auth/login",
            json={"username": "smoke", "password": user_password, "device_name": "smoke test"},
            headers=nginx(f"{FORGED_IP}, {CLIENT_IP}"),  # a forged entry before nginx's own
        )
        expect(login.status_code == 200, f"login ({login.status_code})")
        token = LoginResponse.model_validate(login.json()).token
        auth = {"Authorization": f"Bearer {token}", **nginx()}
        me = TeamSession.model_validate(client.get("/api/v1/me", headers=auth).json())
        expect(me.user.username == "smoke", "GET /me with the token")
        wrong = client.post(
            "/api/v1/auth/login",
            json={"username": "smoke", "password": "wrong-password", "device_name": "x"},
            headers=nginx(),
        )
        expect(wrong.status_code == 401, "wrong password refused")

        step("a document through the blob volume")
        sha = hashlib.sha256(PDF).hexdigest()
        meta_body = {
            "meta": {
                "id": sha,
                "file_name": "SMK_2025Q3.pdf",
                "mime_type": "application/pdf",
                "size_bytes": len(PDF),
                "page_count": 1,
                "doc_type": "bctc_quarterly",
                "ticker": "SMK",
                "period": "2025Q3",
                "uploaded_at": datetime.now(UTC).isoformat(),
            }
        }
        registered = client.put(f"/api/v1/documents/{sha}", json=meta_body, headers=auth)
        expect(registered.status_code == 201, f"register ({registered.status_code})")
        stored = client.put(f"/api/v1/documents/{sha}/file", content=PDF, headers=auth)
        expect(stored.status_code == 201, f"file stored by the non-root API ({stored.status_code})")
        back = client.get(f"/api/v1/documents/{sha}/file", headers=auth)
        expect(back.content == PDF, "file downloads unchanged")
        doc = TeamDocument.model_validate(
            client.get(f"/api/v1/documents/{sha}", headers=auth).json()
        )
        expect(doc.has_file and doc.uploaded_by == "smoke", "document listed with its file")

        step("keyword search over the folded text")
        chunk_body = {
            "chunker_version": 1,
            "chunks": [{"seq": 0, "page": 1, "text": "Nợ vay ngắn hạn tăng mạnh"}],
        }
        chunked = client.put(f"/api/v1/documents/{sha}/chunks", json=chunk_body, headers=auth)
        expect(chunked.status_code == 201, f"chunks stored ({chunked.status_code})")
        found = TeamSearchResult.model_validate(
            client.post("/api/v1/search", json={"query": "NO VAY"}, headers=auth).json()
        )
        expect(
            [(h.document_id, h.seq) for h in found.hits] == [(sha, 0)],
            "found without diacritics",
        )

        step("market data (needs the image's clock and Vietnam session rule)")
        final = last_final_session(datetime.now(UTC))
        day, tomorrow = final - timedelta(days=7), final + timedelta(days=1)
        eod = "/api/v1/market/SMK/eod"
        first = client.post(
            eod, json={"bars": [bar(day, "25000"), bar(tomorrow, "1")]}, headers=auth
        )
        result = MarketUploadResult.model_validate(first.json())
        expect(
            (result.accepted, result.skipped) == (1, 1),
            f"EOD stored, unfinished session skipped ({result})",
        )
        again = client.post(eod, json={"bars": [bar(day, "25100")]}, headers=auth)
        result = MarketUploadResult.model_validate(again.json())
        expect(result.conflicts == 1, "a different value for the same session is logged")
        window = {"provider": "dnse", "start": day.isoformat(), "end": final.isoformat()}
        bars = MarketBarsDownload.model_validate(
            client.get(eod, params=window, headers=auth).json()
        )
        expect([b.close for b in bars.bars] == [Decimal(25000)], "the first value stays")
        fetched = datetime.now(UTC)
        company = CompanyProfile(
            ticker="SMK", name_vi="CTCP Smoke", exchange=Exchange.HOSE,
            sources=[ApiSource(provider="dnse", dataset="profile", fetched_at=fetched)],
        )  # fmt: skip
        body = {"profile": company.model_dump(mode="json"), "fetched_at": fetched.isoformat()}
        put = client.put("/api/v1/market/SMK/profile", json=body, headers=auth)
        expect(put.status_code == 201, f"profile stored ({put.status_code})")
        got = client.get("/api/v1/market/SMK/profile", headers=auth)
        expect(
            ProfileDownload.model_validate(got.json()).profile.name_vi == "CTCP Smoke",
            "profile read back",
        )

        step("a report citing that document, then withdrawn")
        missing = client.post(
            "/api/v1/reports", json=report("rpt_00000000000000aa", "0" * 64), headers=auth
        )
        expect(
            missing.status_code == 409,
            f"a report citing an unknown document ({missing.status_code})",
        )
        rid = "rpt_5e5e5e5e5e5e5e5e"
        shared = client.post("/api/v1/reports", json=report(rid, sha), headers=auth)
        expect(shared.status_code == 201, f"report shared ({shared.status_code})")
        listed = TeamReportList.model_validate(
            client.get("/api/v1/reports", params={"ticker": "SMK"}, headers=auth).json()
        )
        expect(
            [(r.id, r.author.username) for r in listed.reports] == [(rid, "smoke")],
            "listed with its author",
        )
        opened = TeamReportDownload.model_validate(
            client.get(f"/api/v1/reports/{rid}", headers=auth).json()
        )
        expect(opened.report.question == "Sức khoẻ tài chính?", "read back whole")
        gone = client.delete(f"/api/v1/reports/{rid}", headers=auth)
        expect(gone.status_code == 204, f"withdrawn by its author ({gone.status_code})")
        expect(client.get(f"/api/v1/reports/{rid}", headers=auth).status_code == 404, "then gone")

        expect(client.post("/api/v1/auth/logout", headers=auth).status_code == 204, "logout")
        expect(client.get("/api/v1/me", headers=auth).status_code == 401, "token revoked")

    step("database roles, blobs and the audit trail")
    check = compose("exec", "-T", "api", "spinx-admin", "check", check=False)
    expect("role:     spinx_app" in check and "superuser" not in check, "api runs as spinx_app")
    expect("LỖI" not in check, "schema at head, pgvector recent enough")
    blobs = compose("exec", "-T", "api", "spinx-admin", "verify-blobs", check=False)
    expect("1 file, 0 lỗi" in blobs, "verify-blobs")
    conflicts = compose("exec", "-T", "api", "spinx-admin", "market-conflicts", "--ticker", "SMK")
    expect("close 25000→25100" in conflicts, "market-conflicts shows the difference")
    stats = compose("exec", "-T", "api", "spinx-admin", "stats")
    expect("báo cáo nhóm:        1 (1 đã rút)" in stats, "stats counts the withdrawn report")
    denied = compose_run(
        "exec", "-T", "db", "psql", "-U", "spinx_app", "-d", "spinx", "-c", "DELETE FROM audit_log"
    )
    expect("permission denied" in denied.stderr, "spinx_app cannot delete audit rows")
    rows = compose(
        "exec", "-T", "db", "psql", "-U", "postgres", "-d", "spinx", "-At", "-c",
        "SELECT json_agg(json_build_object('action', action, 'ip', host(ip)) ORDER BY id)"
        " FROM audit_log",
    )  # fmt: skip
    audit: list[dict[str, Any]] = json.loads(rows.strip())
    actions = [r["action"] for r in audit]
    expected = [
        "user.create",
        "auth.login",
        "auth.login_failed",
        "document.create",
        "document.file",
        "chunk_set.create",
        "market.eod",
        "market.eod",
        "market.profile",
        "report.share",
        "report.withdraw",
        "auth.logout",
    ]
    expect(actions == expected, f"audit log {actions}")
    ips = {r["ip"] for r in audit[1:]}
    expect(ips == {CLIENT_IP}, f"client address from nginx's entry, forged one ignored ({ips})")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--keep", action="store_true", help="leave the stack running")
    parser.add_argument("--port", type=int, default=18740)
    args = parser.parse_args()
    env = {
        "SPINX_SERVER_PORT": str(args.port),
        "SPINX_SERVER_TAG": "smoke",
        "POSTGRES_PASSWORD": secrets.token_hex(16),
        "SPINX_OWNER_PASSWORD": secrets.token_hex(16),
        "SPINX_APP_PASSWORD": secrets.token_hex(16),
    }
    os.environ.update(env)  # docker compose reads them; nothing is written to disk
    try:
        step("build and start (docker compose up --build --wait)")
        compose("up", "-d", "--build", "--wait")
        run_checks(f"http://127.0.0.1:{args.port}", args.port)
        step("all checks passed")
        return 0
    finally:
        if not args.keep:
            step("tear down (docker compose down -v)")
            compose("down", "-v", "--remove-orphans", check=False)


if __name__ == "__main__":
    sys.exit(main())
