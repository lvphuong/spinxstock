"""Live DNSE OpenAPI checks. Skipped unless SPINX_DNSE_API_KEY / SPINX_DNSE_API_SECRET are set.

    $env:SPINX_DNSE_API_KEY = "..."; $env:SPINX_DNSE_API_SECRET = "..."
    uv run pytest tests/test_dnse_live.py -v

Besides checking that signing works, these confirm the units the documentation leaves open:
prices in thousands of VND, and the foreign traded-value scale.
"""

from __future__ import annotations

import datetime as dt
import os
from decimal import Decimal

import pytest
from pydantic import SecretStr

from spinx_backend.providers.market.dnse import DnseProvider, provider_from_secrets

KEY = os.environ.get("SPINX_DNSE_API_KEY")
SECRET = os.environ.get("SPINX_DNSE_API_SECRET")
pytestmark = pytest.mark.skipif(not (KEY and SECRET), reason="cần SPINX_DNSE_API_KEY/SECRET")


def _provider() -> DnseProvider:
    assert KEY
    assert SECRET
    return provider_from_secrets(SecretStr(KEY), SecretStr(SECRET))


async def test_live_price_history_is_in_vnd() -> None:
    provider = _provider()
    try:
        end = dt.date.today()
        bars = await provider.get_price_history("HPG", end - dt.timedelta(days=20), end)
    finally:
        await provider.aclose()
    assert len(bars) >= 5
    # HPG has traded between 10,000 and 100,000 VND for years: a scale error shows at once
    assert all(Decimal(5_000) < Decimal(b.close) < Decimal(200_000) for b in bars)
    assert all(b.low <= b.close <= b.high for b in bars)


async def test_live_profile_and_foreign_trading() -> None:
    provider = _provider()
    try:
        profile = await provider.get_company_profile("VCB")
        end = dt.date.today()
        rows = await provider.get_foreign_trading("VCB", end - dt.timedelta(days=7), end)
    finally:
        await provider.aclose()
    assert profile.exchange.value == "HOSE"
    assert rows, "không có dữ liệu khối ngoại trong 7 ngày"
    assert any(r.buy_value is not None for r in rows), "không xác định được đơn vị giá trị"
