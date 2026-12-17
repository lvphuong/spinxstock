"""Extracted financial statements, one chosen fact per (line, period)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query

from spinx_backend.api.deps import RuntimeDep
from spinx_backend.contracts.common import Ticker
from spinx_backend.contracts.financials import FinancialsView, ReportScope

router = APIRouter(prefix="/v1/financials", tags=["financials"])


@router.get("/{ticker}", response_model=FinancialsView)
async def get_financials(
    ticker: Ticker,
    runtime: RuntimeDep,
    scope: Annotated[ReportScope, Query()] = ReportScope.CONSOLIDATED,
) -> FinancialsView:
    best = runtime.database().best_facts(ticker, scope)
    facts = sorted(
        best.values(),
        key=lambda f: (f.statement_type.value, f.line_item.canonical_code, f.period),
    )
    return FinancialsView(ticker=ticker, scope=scope, facts=facts)
