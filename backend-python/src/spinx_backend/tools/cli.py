"""Developer CLI over the same services the sidecar uses.

    uv run python -m spinx_backend.tools.cli ingest D:/bctc/FPT_2025.pdf [--ticker FPT]
    uv run python -m spinx_backend.tools.cli documents [--ticker FPT]
    uv run python -m spinx_backend.tools.cli metrics FPT [--prices]
    uv run python -m spinx_backend.tools.cli prices HPG --start 2026-11-01 [--end 2026-11-30]
    uv run python -m spinx_backend.tools.cli index [--ticker FPT]
    uv run python -m spinx_backend.tools.cli ask FPT "Sức khỏe tài chính FPT năm 2025?"

Data goes to ``--data-dir`` (default: ``%APPDATA%/com.spinxstock.app``, the app's own folder,
or ``SPINX_DATA_DIR``); settings come from ``<data-dir>/config/settings.toml`` and ``SPINX_*``
variables. Credentials are never written to disk; they come from the environment:
``SPINX_DNSE_API_KEY``/``SPINX_DNSE_API_SECRET`` (market data), ``SPINX_EMBEDDING_API_KEY``
(Voyage, when embeddings.provider = "api"), and for Claude ``ANTHROPIC_API_KEY`` or an
``ant auth login`` profile. With ``--stored-keys`` a missing variable is read from the keys the
app saved in Windows Credential Manager. ``ask`` makes billed calls to the configured model.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from pydantic import SecretStr

from spinx_backend.analytics.engine import compute_metrics
from spinx_backend.config import AppSettings, load_settings, prepare_data_dir
from spinx_backend.contracts.agent import EventPayload, RunKind, RunRequest, TaskEvent
from spinx_backend.contracts.common import VerificationStatus
from spinx_backend.contracts.system import ProviderSecrets, SecretAccount
from spinx_backend.credential_store import load_stored_secrets
from spinx_backend.documents.ocr import RapidOcrEngine
from spinx_backend.logging_setup import configure_logging
from spinx_backend.platform_tweaks import disable_power_throttling
from spinx_backend.providers.embeddings.base import EmbeddingError
from spinx_backend.providers.factory import build_embeddings, resolve_agent
from spinx_backend.providers.market.base import MarketDataError
from spinx_backend.providers.market.dnse import DnseProvider, provider_from_secrets
from spinx_backend.rag.indexer import embed_pending, index_document_text
from spinx_backend.rag.store import ChunkStore
from spinx_backend.runtime import Runtime
from spinx_backend.runtime_secrets import Secrets
from spinx_backend.services.documents import DocumentStore, ingest_file
from spinx_backend.services.market import MarketService
from spinx_backend.storage.db import Database, database_path


def default_data_dir() -> Path:
    if env := os.environ.get("SPINX_DATA_DIR"):
        return Path(env)
    base = os.environ.get("APPDATA") or str(Path.home() / ".local" / "share")
    return Path(base) / "com.spinxstock.app"


_STORED: ProviderSecrets | None = None  # set by --stored-keys


def _key(env: str, account: SecretAccount) -> SecretStr | None:
    """An environment variable wins; with --stored-keys the app's Credential Manager entry next."""
    value = os.environ.get(env) or (
        getattr(_STORED, account.value) if _STORED is not None else None
    )
    return SecretStr(value) if value else None


def _provider() -> DnseProvider:
    return provider_from_secrets(
        _key("SPINX_DNSE_API_KEY", SecretAccount.DNSE_API_KEY),
        _key("SPINX_DNSE_API_SECRET", SecretAccount.DNSE_API_SECRET),
    )


def _secrets() -> Secrets:
    return Secrets(
        anthropic_api_key=_key("ANTHROPIC_API_KEY", SecretAccount.ANTHROPIC_API_KEY),
        embedding_api_key=_key("SPINX_EMBEDDING_API_KEY", SecretAccount.EMBEDDING_API_KEY),
        dnse_api_key=_key("SPINX_DNSE_API_KEY", SecretAccount.DNSE_API_KEY),
        dnse_api_secret=_key("SPINX_DNSE_API_SECRET", SecretAccount.DNSE_API_SECRET),
    )


def _settings(data_dir: Path) -> AppSettings:
    return load_settings(data_dir / "config" / "settings.toml")


def _progress(stage: str, done: int, total: int, message: str) -> None:
    print(f"\r[{stage}] {done}/{total} {message}".ljust(70), end="", file=sys.stderr, flush=True)


def cmd_ingest(args: argparse.Namespace, data_dir: Path) -> int:
    disable_power_throttling()
    db = Database(database_path(data_dir))
    result = ingest_file(
        Path(args.path).resolve(),
        ticker=args.ticker,
        store=DocumentStore(data_dir / "documents"),
        db=db,
        ocr_factory=RapidOcrEngine,
        full_scan=args.full,
        on_progress=_progress,
    )
    print(file=sys.stderr)
    meta = result.meta
    print(f"Tài liệu {meta.id[:12]}  {meta.ticker} {meta.period}  {meta.ingest_status.value}")
    print(
        f"  Mẫu: {meta.regime.value}  phạm vi: {meta.scope}  kiểm toán: {meta.audit_status.value}"
    )
    print(f"  Trạng thái số liệu: {result.assembly.status_counts()}")
    for warning in result.warnings:
        print(f"  ! {warning}")
    db.close()
    if args.no_index:
        return 0
    return asyncio.run(_index(argparse.Namespace(ticker=None, document=meta.id), data_dir))


def cmd_documents(args: argparse.Namespace, data_dir: Path) -> int:
    db = Database(database_path(data_dir))
    for meta in db.list_documents(args.ticker):
        print(
            f"{meta.id[:12]}  {meta.ticker or '-':6} {meta.period or '-':8} "
            f"{meta.ingest_status.value:13} {meta.file_name}"
        )
    db.close()
    return 0


async def _metrics(args: argparse.Namespace, data_dir: Path) -> int:
    db = Database(database_path(data_dir))
    ticker = args.ticker.upper()
    prices = None
    price_error = None
    provider = _provider()
    if args.prices:
        today = dt.date.today()
        try:
            prices = await MarketService(db, provider).prices(
                ticker, today - dt.timedelta(days=14), today
            )
        except MarketDataError as exc:
            price_error = str(exc)
    result = compute_metrics(
        ticker, db.best_facts(ticker), prices=prices or None, price_error=price_error
    )
    for m in sorted(result.metrics, key=lambda m: (m.category.value, m.metric_id, m.period)):
        if args.period and m.period != args.period:
            continue
        flag = {VerificationStatus.UNVERIFIED: " (chưa xác minh)"}.get(m.status, "")
        value = "Chưa có dữ liệu" if m.value is None else f"{m.value} {m.unit.value}"
        print(f"{m.period:8} {m.label_vi:48} {value}{flag}")
    await provider.aclose()
    db.close()
    return 0


async def _prices(args: argparse.Namespace, data_dir: Path) -> int:
    db = Database(database_path(data_dir))
    provider = _provider()
    try:
        bars = await MarketService(db, provider).prices(
            args.ticker.upper(), args.start, args.end or dt.date.today(), refresh=args.refresh
        )
    finally:
        await provider.aclose()
        db.close()
    for bar in bars:
        print(f"{bar.date}  O {bar.open:>8}  H {bar.high:>8}  L {bar.low:>8}  C {bar.close:>8}  "
              f"KL {bar.volume:>12,}")  # fmt: skip
    return 0


async def _index(args: argparse.Namespace, data_dir: Path) -> int:
    """Full-text index (and vectors) for documents already in the database."""
    disable_power_throttling()
    settings = _settings(data_dir)
    db = Database(database_path(data_dir))
    store = DocumentStore(data_dir / "documents")
    chunks = ChunkStore(db)
    ocr = None
    for meta in db.list_documents(args.ticker):
        if args.document and not meta.id.startswith(args.document.lower()):
            continue
        path = store.original(meta.id)
        if path is None:
            print(f"! {meta.id[:12]}: không còn file gốc", file=sys.stderr)
            continue
        if path.suffix == ".pdf" and ocr is None:
            ocr = RapidOcrEngine()
        result = index_document_text(
            path,
            document_id=meta.id,
            ticker=meta.ticker,
            store=chunks,
            ocr=ocr if path.suffix == ".pdf" else None,
            cache=store.ocr_cache,
            max_pages=settings.rag.max_pages,
            chunk_chars=settings.rag.chunk_chars,
            on_progress=_progress,
        )
        print(file=sys.stderr)
        print(f"{meta.id[:12]}  {meta.file_name}: {result.pages_read} trang, {result.chunks} đoạn")
    embeddings = build_embeddings(settings, _secrets())
    if embeddings is None:
        print("Chưa có API key embedding: chỉ tìm kiếm theo từ khoá.", file=sys.stderr)
    else:
        try:
            added = await embed_pending(chunks, embeddings, on_progress=_progress)
            print(file=sys.stderr)
            print(f"Vector mới ({embeddings.model_id}): {added}")
        except EmbeddingError as exc:
            print(f"\n! Chưa tạo được vector: {exc}", file=sys.stderr)
        aclose = getattr(embeddings, "aclose", None)
        if aclose is not None:
            await aclose()
    db.close()
    return 0


class _PrintContext:
    """Prints the agent's events instead of buffering them for SSE."""

    def __init__(self, request: RunRequest) -> None:
        self._request = request
        self._seq = 0

    @property
    def task_id(self) -> str:
        return "cli"

    @property
    def request(self) -> RunRequest:
        return self._request

    async def emit(self, payload: EventPayload) -> TaskEvent:
        self._seq += 1
        match payload.type:
            case "thinking.summary":
                print(f"\n  · {payload.text}", file=sys.stderr)
            case "tool.call":
                print(f"  → {payload.tool_name} {payload.arguments}", file=sys.stderr)
            case "tool.result":
                print(f"  ← {payload.outcome.value}: {payload.summary}", file=sys.stderr)
            case "message.delta":
                print(payload.text, end="", flush=True)
        return TaskEvent(task_id="cli", seq=self._seq, ts=dt.datetime.now(dt.UTC), payload=payload)


async def _ask(args: argparse.Namespace, data_dir: Path) -> int:
    from spinx_backend.tasks.analysis import AnalysisRunner

    settings = _settings(data_dir)
    if args.provider:
        settings.llm.provider = args.provider
    if args.effort:
        settings.llm.effort = args.effort
    runtime = Runtime(
        settings=settings, auth_token=SecretStr("cli"), data_dir=data_dir, secrets=_secrets()
    )
    config = resolve_agent(settings, args.profile)
    if args.model:
        config = type(config)(config.provider, args.model, config.effort, config.max_tokens,
                              config.max_turns)  # fmt: skip
    request = RunRequest(kind=RunKind.ANALYSIS, ticker=args.ticker.upper(), question=args.question)
    print(f"Model: {config.provider}/{config.model}, effort {config.effort}", file=sys.stderr)
    try:
        outcome = await AnalysisRunner(runtime, config, runtime.llm(config.provider)).run(
            _PrintContext(request)
        )
        report = runtime.database().get_report(outcome.report_id or "")
        assert report is not None
        grounding = report.grounding
        print(f"\n\nBáo cáo {report.id}: {grounding.checked_numbers} con số, "
              f"{'đạt' if grounding.passed else 'CHƯA ĐẠT'} kiểm tra", file=sys.stderr)  # fmt: skip
        for problem in grounding.unmatched:
            print(f"  ! {problem}", file=sys.stderr)
        for citation in report.citations:
            print(f"  [^{citation.id}] {citation.source.model_dump_json(exclude_none=True)}",
                  file=sys.stderr)  # fmt: skip
        usage = outcome.usage
        print(f"Token: vào {usage.input_tokens} (cache {usage.cache_read_input_tokens}), "
              f"ra {usage.output_tokens}", file=sys.stderr)  # fmt: skip
    finally:
        await runtime.aclose()
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="spinx-cli")
    parser.add_argument("--data-dir", type=Path, default=None)
    parser.add_argument("-v", "--verbose", action="store_true")
    parser.add_argument(
        "--stored-keys",
        action="store_true",
        help="Dùng API key app đã lưu trong Windows Credential Manager khi thiếu biến môi trường",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("ingest", help="Bóc tách một file BCTC (PDF/Excel) vào CSDL")
    p.add_argument("path")
    p.add_argument("--ticker")
    p.add_argument("--full", action="store_true", help="Đọc toàn bộ tài liệu")
    p.add_argument("--no-index", action="store_true", help="Không tạo chỉ mục tìm kiếm")
    p = sub.add_parser("documents", help="Liệt kê tài liệu đã bóc tách")
    p.add_argument("--ticker")
    p = sub.add_parser("metrics", help="Tính chỉ số tài chính")
    p.add_argument("ticker")
    p.add_argument("--period")
    p.add_argument("--prices", action="store_true", help="Lấy giá DNSE để tính P/E, P/B")
    p = sub.add_parser("prices", help="Giá EOD từ DNSE (có cache)")
    p.add_argument("ticker")
    p.add_argument("--start", type=dt.date.fromisoformat, required=True)
    p.add_argument("--end", type=dt.date.fromisoformat)
    p.add_argument("--refresh", action="store_true")
    p = sub.add_parser("index", help="Tạo chỉ mục toàn văn + vector cho tài liệu đã nạp")
    p.add_argument("--ticker")
    p.add_argument("--document", help="id tài liệu (hoặc vài ký tự đầu)")
    p = sub.add_parser("ask", help="Chạy agent phân tích (gọi model, có tính phí)")
    p.add_argument("ticker")
    p.add_argument("question")
    p.add_argument("--provider", choices=["anthropic", "local"])
    p.add_argument("--model")
    p.add_argument("--effort", choices=["low", "medium", "high", "xhigh", "max"])
    p.add_argument("--profile", help="Tên mục [agents.<tên>] trong settings.toml")
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")  # Vietnamese output on Windows consoles

    configure_logging(level="DEBUG" if args.verbose else "WARNING")
    if args.stored_keys:
        global _STORED
        _STORED = load_stored_secrets()
    data_dir = args.data_dir or default_data_dir()
    prepare_data_dir(data_dir)
    match args.command:
        case "ingest":
            return cmd_ingest(args, data_dir)
        case "documents":
            return cmd_documents(args, data_dir)
        case "metrics":
            return asyncio.run(_metrics(args, data_dir))
        case "prices":
            return asyncio.run(_prices(args, data_dir))
        case "index":
            return asyncio.run(_index(args, data_dir))
        case "ask":
            return asyncio.run(_ask(args, data_dir))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
