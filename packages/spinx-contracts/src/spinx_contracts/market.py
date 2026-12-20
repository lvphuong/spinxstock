"""End-of-day market data. The MVP is fundamentals-first: no intraday or realtime feed."""

from __future__ import annotations

import datetime as dt

from pydantic import Field

from spinx_contracts.common import ContractModel, DecimalStr, Exchange, SourceRef, Ticker
from spinx_contracts.financials import AccountingRegime

#: Vietnam time. A fixed UTC+7 (no daylight saving since 1975), so it needs no tz database: the
#: team server's slim image has none.
VN_TZ = dt.timezone(dt.timedelta(hours=7), "ICT")
#: A session's end-of-day data is final after the close (ATC, then the post-close session).
SESSION_CLOSE = dt.time(15, 30)


def last_final_session(now: dt.datetime) -> dt.date:
    """The latest date whose end-of-day data is final (weekends roll back to Friday). Shared by
    the app (what it caches) and the team server (what it accepts from members)."""
    local = now.astimezone(VN_TZ)
    day = local.date() if local.time() >= SESSION_CLOSE else local.date() - dt.timedelta(days=1)
    while day.weekday() >= 5:
        day -= dt.timedelta(days=1)
    return day


class PriceBarEOD(ContractModel):
    ticker: Ticker
    date: dt.date
    open: DecimalStr
    high: DecimalStr
    low: DecimalStr
    close: DecimalStr
    volume: int = Field(ge=0)
    traded_value: DecimalStr | None = None
    adjusted: bool | None = Field(
        description=(
            "Giá đã điều chỉnh theo sự kiện quyền (cổ tức, phát hành); null khi nguồn không nêu rõ."
        )
    )
    sources: list[SourceRef] = Field(min_length=1)


class CompanyProfile(ContractModel):
    ticker: Ticker
    name_vi: str
    exchange: Exchange
    industry: str | None = None
    regime: AccountingRegime = Field(
        default=AccountingRegime.UNKNOWN,
        description="Mẫu BCTC doanh nghiệp áp dụng (doanh nghiệp / ngân hàng / chứng khoán...).",
    )
    shares_outstanding: int | None = Field(default=None, ge=0)
    sources: list[SourceRef] = Field(min_length=1)


class ValuationSnapshot(ContractModel):
    """Point-in-time valuation multiples, all computed by the analytics engine."""

    ticker: Ticker
    as_of: dt.date
    price: DecimalStr | None = None
    market_cap: DecimalStr | None = None
    eps_ttm: DecimalStr | None = None
    bvps: DecimalStr | None = None
    pe_ttm: float | None = None
    pb: float | None = None
    ev_ebitda: float | None = None
    sources: list[SourceRef] = Field(min_length=1)


class ForeignTradingDay(ContractModel):
    """Foreign investors' matched trading in one session (order-matching board), end of day."""

    ticker: Ticker
    date: dt.date
    buy_volume: int = Field(ge=0)
    sell_volume: int = Field(ge=0)
    buy_value: DecimalStr | None = Field(
        description="Giá trị mua khớp lệnh, VND; null khi không xác định được đơn vị của nguồn."
    )
    sell_value: DecimalStr | None = Field(description="Giá trị bán khớp lệnh, VND.")
    net_volume: int = Field(description="Mua ròng (âm: bán ròng), cổ phiếu.")
    net_value: DecimalStr | None = Field(description="Giá trị mua ròng (âm: bán ròng), VND.")
    room_remaining: int | None = Field(
        default=None, ge=0, description="Khối lượng nhà đầu tư nước ngoài còn được mua."
    )
    sources: list[SourceRef] = Field(min_length=1)


class MarketStatus(ContractModel):
    provider: str
    configured: bool = Field(description="Đã có thông tin xác thực (API key) cho nhà cung cấp.")
    team: bool = Field(
        default=False,
        description=(
            "Đã đăng nhập máy chủ nhóm có chia sẻ dữ liệu thị trường: thiếu key thì giá, khối ngoại"
            " và hồ sơ vẫn lấy được từ phần thành viên khác đã chia sẻ."
        ),
    )
    message: str | None = None
