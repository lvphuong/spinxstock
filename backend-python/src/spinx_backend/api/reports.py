"""Saved analysis reports."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query, status

from spinx_backend.api.deps import RuntimeDep
from spinx_backend.contracts.common import ErrorCode, Ticker
from spinx_backend.contracts.report import Report, ReportSummary
from spinx_backend.errors import ApiError

router = APIRouter(prefix="/v1/reports", tags=["reports"])


@router.get("", response_model=list[ReportSummary])
async def list_reports(
    runtime: RuntimeDep, ticker: Annotated[Ticker | None, Query()] = None
) -> list[ReportSummary]:
    return [ReportSummary.of(r) for r in runtime.database().list_reports(ticker)]


@router.get("/{report_id}", response_model=Report)
async def get_report(report_id: str, runtime: RuntimeDep) -> Report:
    report = runtime.database().get_report(report_id)
    if report is None:
        raise ApiError(404, ErrorCode.NOT_FOUND, "Không tìm thấy báo cáo", detail=report_id)
    return report


@router.delete("/{report_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_report(report_id: str, runtime: RuntimeDep) -> None:
    if not runtime.database().delete_report(report_id):
        raise ApiError(404, ErrorCode.NOT_FOUND, "Không tìm thấy báo cáo", detail=report_id)
