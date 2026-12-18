"""Financial metrics computed from the stored facts (and the latest close for valuation)."""

from __future__ import annotations

import datetime as dt
from typing import Annotated

from fastapi import APIRouter, Query

from spinx_backend.api.deps import RuntimeDep
from spinx_backend.services.analytics import metrics_for
from spinx_contracts.analytics import MetricSet
from spinx_contracts.common import Ticker
from spinx_contracts.financials import ReportScope

router = APIRouter(prefix="/v1/analytics", tags=["analytics"])


@router.get("/{ticker}", response_model=MetricSet)
async def get_metrics(
    ticker: Ticker,
    runtime: RuntimeDep,
    scope: Annotated[ReportScope, Query()] = ReportScope.CONSOLIDATED,
    valuation: Annotated[
        bool, Query(description="Tính P/E, P/B theo giá đóng cửa gần nhất.")
    ] = True,
) -> MetricSet:
    result = await metrics_for(
        runtime.database(), runtime.market(), ticker, scope, valuation=valuation
    )
    return MetricSet(ticker=ticker, as_of=dt.datetime.now(dt.UTC), metrics=result.metrics)
