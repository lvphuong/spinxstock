"""Map extracted statement rows to canonical line items.

* Enterprise templates (TT200/TT99): by the printed "Mã số".
* Bank templates (no codes): by label, with a monotonic weighted alignment between the rows
  and the template order (a sequence alignment, like diff). This tells identical labels apart
  ("Chứng khoán kinh doanh" item vs. sub-item) and tolerates OCR noise, missing lines and extra
  lines that the template does not know. Rows that match nothing are kept as unmapped.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from spinx_backend.contracts.financials import AccountingRegime, StatementType
from spinx_backend.documents.bank_taxonomy import BANK_TEMPLATES, TemplateLine
from spinx_backend.documents.statements import StatementRow
from spinx_backend.documents.taxonomy import STATEMENT_PREFIX, line_defs, unmapped_canonical
from spinx_backend.documents.text import fold, similarity

MATCH_THRESHOLD = 0.75
LEVEL_BONUS = 0.05
INDENT_STEP = 4.0  # points of extra indentation that mark a sub-item


@dataclass(frozen=True, slots=True)
class MappedRow:
    row: StatementRow
    key: str  # key used by the identity rules: "270" (enterprise) or "TOTAL_ASSETS" (bank)
    canonical: str  # e.g. "BS.TOTAL_ASSETS" or "BS.UNMAPPED.C123"
    label: str  # standard label when mapped, else the printed label
    mapped: bool
    score: float | None = None  # label similarity (bank alignment)


def normalise_code(code: str) -> str:
    return code.strip().lower()


def map_coded_rows(
    rows: list[StatementRow],
    regime: AccountingRegime,
    statement: StatementType,
    cash_flow_method: str | None = None,
) -> list[MappedRow]:
    defs = line_defs(regime, statement, cash_flow_method)
    out: list[MappedRow] = []
    for row in rows:
        if row.code is None:
            key = unmapped_canonical(statement, None, row.label_key)
            out.append(MappedRow(row, key, key, row.label, mapped=False))
            continue
        code = normalise_code(row.code)
        definition = defs.get(code)
        if definition is None:
            out.append(
                MappedRow(
                    row, code, unmapped_canonical(statement, code, row.label_key), row.label, False
                )
            )
        else:
            out.append(MappedRow(row, code, definition.canonical, definition.label, mapped=True))
    return out


_ENUMERATOR = re.compile(r"^(?:(?:[ivx]{1,4}|\d{1,2}|[a-h])\s+)+")


def strip_enumerator(label_key: str) -> str:
    """Drop item numbering: "01 thu nhap lai" / "iii luu chuyen" / "a nguyen gia"."""
    return _ENUMERATOR.sub("", label_key)


def label_score(label_key: str, variant: str) -> float:
    """Similarity of a folded printed label to a folded template label. Labels often carry
    extra words (a parenthetical, a leading heading fragment); prefix/suffix windows of the
    template's length are scored too, with a small penalty that grows with the extra text."""
    if not label_key:
        return 0.0
    best = similarity(label_key, variant)
    extra = len(label_key) - len(variant)
    if extra < -3 and len(label_key) >= 12:
        # Truncated label (second line lost): compare with the template's beginning.
        missing = -extra / len(variant)
        best = max(best, similarity(label_key, variant[: len(label_key) + 2]) - 0.15 * missing)
    if extra > 3:
        penalty = 0.1 * extra / len(label_key)
        window = len(variant) + 2
        best = max(
            best,
            similarity(label_key[:window], variant) - penalty,
            similarity(label_key[-window:], variant) - penalty - 0.02,
        )
    return best


def _row_levels(rows: list[StatementRow]) -> list[int]:
    """1 for items, 2 for sub-items, from indentation relative to the page's leftmost label."""
    by_page: dict[int, float] = {}
    for row in rows:
        if row.indent > 0:
            by_page[row.page_number] = min(by_page.get(row.page_number, row.indent), row.indent)
    levels = []
    for row in rows:
        base = by_page.get(row.page_number, row.indent)
        levels.append(2 if row.indent - base >= INDENT_STEP else 1)
    return levels


def align_rows(
    rows: list[StatementRow], template: tuple[TemplateLine, ...], statement: StatementType
) -> list[MappedRow]:
    n, m = len(rows), len(template)
    keys = [strip_enumerator(fold(row.label)) for row in rows]
    levels = _row_levels(rows)
    score = [[0.0] * m for _ in range(n)]
    for i in range(n):
        for j, line in enumerate(template):
            s = max(label_score(keys[i], v) for v in line.variants)
            if s >= MATCH_THRESHOLD and levels[i] == min(line.level, 2):
                s += LEVEL_BONUS
            score[i][j] = s
    # dp[i][j]: best total for rows[:i] against template[:j]
    dp = [[0.0] * (m + 1) for _ in range(n + 1)]
    move = [[0] * (m + 1) for _ in range(n + 1)]  # 0 skip row, 1 skip template, 2 match
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            best, how = dp[i - 1][j], 0
            if dp[i][j - 1] > best:
                best, how = dp[i][j - 1], 1
            s = score[i - 1][j - 1]
            if s >= MATCH_THRESHOLD and dp[i - 1][j - 1] + s > best:
                best, how = dp[i - 1][j - 1] + s, 2
            dp[i][j], move[i][j] = best, how
    matched: dict[int, int] = {}
    i, j = n, m
    while i > 0 and j > 0:
        how = move[i][j]
        if how == 2:
            matched[i - 1] = j - 1
            i, j = i - 1, j - 1
        elif how == 1:
            j -= 1
        else:
            i -= 1
    prefix = STATEMENT_PREFIX[statement]
    out: list[MappedRow] = []
    for idx, row in enumerate(rows):
        if idx in matched:
            line = template[matched[idx]]
            out.append(
                MappedRow(
                    row,
                    line.name,
                    f"{prefix}.{line.name}",
                    line.label,
                    mapped=True,
                    score=round(score[idx][matched[idx]], 3),
                )
            )
        else:
            canonical = unmapped_canonical(statement, None, keys[idx] or f"row p{row.page_number}")
            out.append(MappedRow(row, canonical, canonical, row.label, mapped=False))
    return out


def map_rows(
    rows: list[StatementRow],
    regime: AccountingRegime,
    statement: StatementType,
    *,
    has_codes: bool,
    cash_flow_method: str | None = None,
) -> list[MappedRow]:
    if has_codes:
        return map_coded_rows(rows, regime, statement, cash_flow_method)
    template = BANK_TEMPLATES.get(statement) if regime is AccountingRegime.BANK_SBV else None
    if template:
        return align_rows(rows, template, statement)
    return map_coded_rows(rows, regime, statement, cash_flow_method)
