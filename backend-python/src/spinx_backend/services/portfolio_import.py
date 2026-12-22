"""Import statements into a portfolio ledger, and export the ledger as CSV (P2).

Preview and commit are two calls with nothing kept in between: the commit reads the file again
and refuses it when its hash differs from the one the user saw. Duplicates are decided against the
ledger at both steps: a broker line by its key, a spinxstock CSV line without a key by content.

The file itself is never copied into the app's data: only its name and hash are recorded.
"""

from __future__ import annotations

import datetime as dt
from collections import Counter
from dataclasses import replace
from pathlib import Path

from spinx_backend.portfolio.ledger import LedgerError
from spinx_backend.portfolio.statements import (
    ParsedRow,
    ParsedStatement,
    StatementReadError,
    parse_statement,
    read_bytes,
    sha256_hex,
)
from spinx_backend.portfolio.statements.template import content_key, write_csv
from spinx_backend.portfolio.store import PortfolioStore
from spinx_contracts.portfolio import (
    STATEMENT_LABELS,
    ImportRow,
    ImportRowStatus,
    Portfolio,
    StatementCommitRequest,
    StatementCommitResult,
    StatementPreview,
    TransactionDraft,
    TransactionInput,
    TransactionSource,
)

_IN_LEDGER = "Đã có trong sổ."
_REPEATED = "Trùng với một dòng phía trên trong file."


def _loose_key(tx: TransactionInput) -> tuple[object, ...]:
    return (tx.trade_date, tx.kind, tx.ticker, tx.quantity, tx.price, tx.amount)


def _classify(
    store: PortfolioStore, portfolio_id: str, statement: ParsedStatement
) -> list[ParsedRow]:
    """Mark the candidate rows already in the ledger (or repeated in the file) as duplicates."""
    keys = store.dedup_keys(portfolio_id)
    ledger = store.transactions(portfolio_id)
    by_content = Counter(content_key(t) for t in ledger)
    manual = Counter(_loose_key(t) for t in ledger if t.source is TransactionSource.MANUAL)
    seen: set[str] = set()
    out: list[ParsedRow] = []
    for row in statement.rows:
        if row.status is not ImportRowStatus.NEW or row.transaction is None:
            out.append(row)
            continue
        if row.dedup_key is not None:
            if row.dedup_key in keys or row.dedup_key in seen:
                message = _IN_LEDGER if row.dedup_key in keys else _REPEATED
                out.append(replace(row, status=ImportRowStatus.DUPLICATE, message=message))
                continue
            seen.add(row.dedup_key)
            loose = _loose_key(row.transaction)
            if manual[loose] > 0:
                manual[loose] -= 1
                out.append(
                    replace(
                        row,
                        message=(
                            "Có thể trùng một giao dịch nhập tay cùng ngày, cùng số lượng và giá; "
                            "kiểm tra trước khi nhập."
                        ),
                    )
                )
                continue
            out.append(row)
            continue
        key = content_key(row.transaction)
        if by_content[key] > 0:
            by_content[key] -= 1
            out.append(replace(row, status=ImportRowStatus.DUPLICATE, message=_IN_LEDGER))
            continue
        out.append(row)
    return out


def _in_order(rows: list[ParsedRow]) -> list[ParsedRow]:
    """Rows in the order they happened, which is the order the ledger numbers them in."""
    return sorted(rows, key=lambda r: (r.transaction.trade_date, r.order_key, r.row_no))  # type: ignore[union-attr]


def _read(path_text: str) -> tuple[Path, bytes, ParsedStatement]:
    path = Path(path_text)
    data = read_bytes(path)
    return path, data, parse_statement(data, path.suffix)


def preview(store: PortfolioStore, portfolio: Portfolio, path_text: str) -> StatementPreview:
    """Blocking (reads and parses the file): run it in a worker thread."""
    path, data, statement = _read(path_text)
    rows = _classify(store, portfolio.id, statement)
    warnings = list(statement.warnings)

    new = [r for r in rows if r.status is ImportRowStatus.NEW]
    if new:
        try:
            store.add(
                portfolio.id,
                [r.transaction for r in _in_order(new) if r.transaction is not None],
                dt.datetime.now(dt.UTC),
                source=TransactionSource.IMPORT,
                dry_run=True,
            )
        except LedgerError as exc:
            warnings.insert(
                0,
                f"Nếu nhập tất cả dòng mới, sổ sẽ không hợp lệ: {exc.message} Hãy nhập Số dư "
                "đầu kỳ cho các mã đã nắm từ trước khoảng ngày của sao kê, hoặc bỏ chọn dòng đó.",
            )

    counts = Counter(r.status for r in rows)
    return StatementPreview(
        parser=statement.parser,
        parser_label=STATEMENT_LABELS[statement.parser],
        file_name=path.name,
        file_sha256=sha256_hex(data),
        period_start=statement.period_start,
        period_end=statement.period_end,
        rows=[
            ImportRow(
                row_no=r.row_no,
                status=r.status,
                transaction=(
                    TransactionDraft.model_validate(r.transaction.model_dump())
                    if r.transaction is not None
                    else None
                ),
                source_text=r.source_text[:500] if r.source_text else None,
                message=r.message,
            )
            for r in rows
        ],
        new_count=counts[ImportRowStatus.NEW],
        duplicate_count=counts[ImportRowStatus.DUPLICATE],
        skipped_count=counts[ImportRowStatus.SKIPPED],
        error_count=counts[ImportRowStatus.ERROR],
        warnings=warnings,
    )


def commit(
    store: PortfolioStore,
    portfolio: Portfolio,
    request: StatementCommitRequest,
    now: dt.datetime,
) -> StatementCommitResult:
    """Blocking. Raises :class:`StatementReadError` or :class:`LedgerError`."""
    path, data, statement = _read(request.path)
    if sha256_hex(data) != request.file_sha256:
        raise StatementReadError("File đã thay đổi sau khi xem trước; hãy xem trước lại.")
    wanted = set(request.accept_rows)
    rows = _classify(store, portfolio.id, statement)
    chosen = [
        r
        for r in rows
        if r.row_no in wanted and r.status is ImportRowStatus.NEW and r.transaction is not None
    ]
    skipped = len(wanted) - len(chosen)
    if not chosen:
        return StatementCommitResult(import_id=None, added=0, skipped=skipped)
    ordered = _in_order(chosen)
    import_id, added = store.import_rows(
        portfolio.id,
        [r.transaction for r in ordered if r.transaction is not None],
        [r.dedup_key for r in ordered],
        now,
        file_name=path.name[:255],
        file_sha256=request.file_sha256,
        parser=statement.parser.value,
        skipped=skipped,
    )
    return StatementCommitResult(import_id=import_id, added=len(added), skipped=skipped)


def export_csv(store: PortfolioStore, portfolio: Portfolio) -> bytes:
    return write_csv(store.transactions_with_keys(portfolio.id))


__all__ = ["StatementReadError", "commit", "export_csv", "preview"]
