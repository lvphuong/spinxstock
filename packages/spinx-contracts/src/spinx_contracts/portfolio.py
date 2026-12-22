"""Portfolio: a ledger of transactions kept on this machine, and what it adds up to (ADR 0012).

Only transactions are stored. Positions, cost, profit and dividends are recomputed from the
ledger every time, so correcting an old transaction corrects everything after it. Nothing here
goes to the team server or to an LLM.

Money is VND (:data:`DecimalStr`); quantities are whole shares; percentages are floats.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Self

from pydantic import Field, StringConstraints, field_validator, model_validator

from spinx_contracts.analytics import Metric
from spinx_contracts.common import (
    ContractModel,
    DecimalStr,
    Exchange,
    PeriodId,
    SourceRef,
    Ticker,
)
from spinx_contracts.financials import Unit
from spinx_contracts.watchlist import LastClose

PORTFOLIO_ID_PATTERN = r"^pf_[0-9a-f]{16}$"
TRANSACTION_ID_PATTERN = r"^tx_[0-9a-f]{16}$"

PortfolioId = Annotated[
    str,
    StringConstraints(pattern=PORTFOLIO_ID_PATTERN),
    Field(description="Mã danh mục: 'pf_' + 16 ký tự hex."),
]
TransactionId = Annotated[
    str,
    StringConstraints(pattern=TRANSACTION_ID_PATTERN),
    Field(description="Mã giao dịch trong sổ: 'tx_' + 16 ký tự hex."),
]

MAX_PCT = 10
MAX_QUANTITY = 10_000_000_000


# --------------------------------------------------------------------------------------------
# Portfolios
# --------------------------------------------------------------------------------------------


class PortfolioInput(ContractModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
    broker: str | None = Field(default=None, max_length=80, description="Công ty chứng khoán.")
    track_cash: bool = Field(
        default=False,
        description=(
            "Theo dõi tiền mặt: cần nhập cả nộp/rút tiền. Tắt thì danh mục chỉ gồm cổ phiếu."
        ),
    )
    buy_fee_pct: DecimalStr | None = Field(
        default=None, description="Tỷ lệ phí mua (%), chỉ dùng để điền sẵn form."
    )
    sell_fee_pct: DecimalStr | None = Field(
        default=None, description="Tỷ lệ phí bán (%), chỉ dùng để điền sẵn form."
    )
    sell_tax_pct: DecimalStr | None = Field(
        default=None, description="Thuế bán (%), chỉ dùng để điền sẵn form."
    )

    @field_validator("broker")
    @classmethod
    def _blank_broker(cls, value: str | None) -> str | None:
        value = value.strip() if value is not None else None
        return value or None

    @field_validator("buy_fee_pct", "sell_fee_pct", "sell_tax_pct")
    @classmethod
    def _rate(cls, value: Decimal | None) -> Decimal | None:
        if value is not None and not 0 <= value <= MAX_PCT:
            msg = f"Tỷ lệ phí/thuế phải trong khoảng 0–{MAX_PCT}%"
            raise ValueError(msg)
        return value


class Portfolio(PortfolioInput):
    id: PortfolioId
    created_at: dt.datetime


# --------------------------------------------------------------------------------------------
# Transactions
# --------------------------------------------------------------------------------------------


class TransactionKind(StrEnum):
    BUY = "buy"
    SELL = "sell"
    OPENING = "opening"  # opening balance / shares moved in, with their average cost
    TRANSFER_OUT = "transfer_out"
    DIVIDEND_CASH = "dividend_cash"
    DIVIDEND_STOCK = "dividend_stock"  # stock dividend, bonus shares, split
    RIGHTS = "rights"  # shares bought through a rights issue
    DEPOSIT = "deposit"
    WITHDRAW = "withdraw"
    FEE = "fee"  # custody fee, margin interest...
    INTEREST = "interest"  # interest on cash


TRANSACTION_LABELS: dict[TransactionKind, str] = {
    TransactionKind.BUY: "Mua",
    TransactionKind.SELL: "Bán",
    TransactionKind.OPENING: "Số dư đầu kỳ",
    TransactionKind.TRANSFER_OUT: "Chuyển ra",
    TransactionKind.DIVIDEND_CASH: "Cổ tức tiền",
    TransactionKind.DIVIDEND_STOCK: "Cổ tức cổ phiếu",
    TransactionKind.RIGHTS: "Mua quyền phát hành",
    TransactionKind.DEPOSIT: "Nộp tiền",
    TransactionKind.WITHDRAW: "Rút tiền",
    TransactionKind.FEE: "Phí khác",
    TransactionKind.INTEREST: "Lãi tiền gửi",
}

_FIELD_LABELS = {
    "ticker": "mã",
    "quantity": "số lượng",
    "price": "giá",
    "amount": "số tiền",
    "fee": "phí",
    "tax": "thuế",
    "ex_date": "ngày GDKHQ",
    "settle_date": "ngày về",
}

# (required, optional) fields per kind; every other field must be left empty.
_RULES: dict[TransactionKind, tuple[tuple[str, ...], tuple[str, ...]]] = {
    TransactionKind.BUY: (("ticker", "quantity", "price"), ("fee",)),
    TransactionKind.SELL: (("ticker", "quantity", "price"), ("fee", "tax")),
    TransactionKind.OPENING: (("ticker", "quantity", "price"), ()),
    TransactionKind.TRANSFER_OUT: (("ticker", "quantity"), ()),
    TransactionKind.DIVIDEND_CASH: (("ticker", "amount"), ("ex_date", "tax")),
    TransactionKind.DIVIDEND_STOCK: (("ticker", "quantity"), ("ex_date",)),
    TransactionKind.RIGHTS: (("ticker", "quantity", "price"), ("ex_date", "settle_date", "fee")),
    TransactionKind.DEPOSIT: (("amount",), ()),
    TransactionKind.WITHDRAW: (("amount",), ()),
    TransactionKind.FEE: (("amount",), ()),
    TransactionKind.INTEREST: (("amount",), ("tax",)),
}


def transaction_fields(kind: TransactionKind) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The (required, optional) fields of a transaction of ``kind``."""
    return _RULES[kind]


def _join(fields: list[str]) -> str:
    return ", ".join(_FIELD_LABELS[f] for f in fields)


class TransactionSource(StrEnum):
    MANUAL = "manual"
    IMPORT = "import"  # from a broker statement or the spinxstock CSV


class TransactionInput(ContractModel):
    kind: TransactionKind
    trade_date: dt.date = Field(
        description=(
            "Ngày khớp lệnh / ngày thực hiện. Cổ tức: ngày nhận tiền hoặc ngày cổ phiếu về. "
            "Quyền mua: ngày nộp tiền."
        )
    )
    ex_date: dt.date | None = Field(
        default=None,
        description="Ngày GDKHQ của cổ tức hoặc quyền mua; bỏ trống thì coi như trade_date.",
    )
    settle_date: dt.date | None = Field(
        default=None,
        description="Quyền mua: ngày cổ phiếu về tài khoản; trước đó là 'chờ về'.",
    )
    ticker: Ticker | None = None
    quantity: int | None = Field(default=None, gt=0, le=MAX_QUANTITY)
    price: DecimalStr | None = Field(
        default=None, description="VND/cổ phiếu. Số dư đầu kỳ: giá vốn bình quân."
    )
    amount: DecimalStr | None = Field(
        default=None,
        description=(
            "VND. Cổ tức tiền: số trước thuế; nếu chỉ biết số thực nhận thì nhập số đó và để "
            "trống thuế."
        ),
    )
    fee: DecimalStr | None = Field(default=None, description="VND.")
    tax: DecimalStr | None = Field(
        default=None, description="VND: thuế bán, hoặc thuế đã khấu trừ của cổ tức/lãi."
    )
    note: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def _fields_of_kind(self) -> Self:
        label = TRANSACTION_LABELS[self.kind]
        required, optional = _RULES[self.kind]
        missing = [f for f in required if getattr(self, f) is None]
        if missing:
            msg = f"Giao dịch {label} cần {_join(missing)}."
            raise ValueError(msg)
        allowed = set(required) | set(optional)
        extra = [f for f in _FIELD_LABELS if f not in allowed and getattr(self, f) is not None]
        if extra:
            msg = f"Giao dịch {label} không dùng {_join(extra)}."
            raise ValueError(msg)
        if self.price is not None and (
            self.price < 0 or (self.price == 0 and self.kind is not TransactionKind.OPENING)
        ):
            msg = f"Giá của giao dịch {label} phải lớn hơn 0."
            raise ValueError(msg)
        if self.amount is not None and self.amount <= 0:
            msg = f"Số tiền của giao dịch {label} phải lớn hơn 0."
            raise ValueError(msg)
        for name in ("fee", "tax"):
            value = getattr(self, name)
            if value is not None and value < 0:
                msg = f"{_FIELD_LABELS[name].capitalize()} không được âm."
                raise ValueError(msg)
        if self.tax is not None and self.amount is not None and self.tax > self.amount:
            msg = "Thuế khấu trừ không được lớn hơn số tiền."
            raise ValueError(msg)
        if self.ex_date is not None and self.ex_date > self.trade_date:
            msg = "Ngày GDKHQ phải trước hoặc trùng ngày nhận/ngày nộp tiền."
            raise ValueError(msg)
        if self.settle_date is not None and self.settle_date < self.trade_date:
            msg = "Ngày cổ phiếu về phải sau hoặc trùng ngày nộp tiền."
            raise ValueError(msg)
        return self


class Transaction(TransactionInput):
    id: TransactionId
    portfolio_id: PortfolioId
    seq: int = Field(ge=0, description="Thứ tự nhập trong cùng ngày.")
    source: TransactionSource = TransactionSource.MANUAL
    import_id: str | None = None
    created_at: dt.datetime
    updated_at: dt.datetime


# --------------------------------------------------------------------------------------------
# What the ledger adds up to
# --------------------------------------------------------------------------------------------


class Holding(ContractModel):
    ticker: Ticker
    name_vi: str | None = None
    exchange: Exchange | None = None
    quantity: int = Field(ge=0, description="Số cổ phiếu được hưởng, gồm phần chờ về.")
    pending_quantity: int = Field(
        default=0, ge=0, description="Phần chưa về tài khoản (cổ tức cổ phiếu, quyền mua)."
    )
    avg_cost: DecimalStr = Field(description="Giá vốn bình quân, VND/cổ phiếu, đã gồm phí mua.")
    cost_value: DecimalStr = Field(description="Tổng giá vốn đang nắm, VND.")
    last_close: LastClose | None = None
    market_value: DecimalStr | None = Field(
        default=None, description="Số lượng × giá đóng cửa; null khi chưa có giá."
    )
    unrealized_pl: DecimalStr | None = None
    unrealized_pct: float | None = None
    weight_pct: float | None = Field(
        default=None,
        description="Tỷ trọng theo giá trị; null khi có mã trong danh mục chưa có giá.",
    )
    realized_pl: DecimalStr = Field(description="Lãi/lỗ đã thực hiện của mã, VND.")
    dividend_income: DecimalStr = Field(description="Cổ tức tiền sau thuế đã được hưởng, VND.")
    key_metrics: list[Metric] = Field(default_factory=list)
    latest_period: PeriodId | None = None
    document_count: int = Field(default=0, ge=0)
    notes: list[str] = Field(default_factory=list)


class ClosedPosition(ContractModel):
    """A ticker no longer held that still counts: realized profit or dividends."""

    ticker: Ticker
    name_vi: str | None = None
    realized_pl: DecimalStr
    dividend_income: DecimalStr
    last_date: dt.date


class PortfolioTotals(ContractModel):
    as_of: dt.date = Field(description="Ngày tính sổ.")
    price_date: dt.date | None = Field(
        default=None, description="Phiên giá đóng cửa mới nhất được dùng."
    )
    holding_count: int = Field(ge=0)
    cost_value: DecimalStr
    market_value: DecimalStr | None = Field(
        default=None, description="null khi có mã chưa có giá (xem missing_prices)."
    )
    unrealized_pl: DecimalStr | None = None
    unrealized_pct: float | None = None
    realized_pl: DecimalStr
    dividend_income: DecimalStr
    dividend_receivable: DecimalStr = Field(
        description="Cổ tức tiền đã qua ngày GDKHQ nhưng chưa nhận."
    )
    interest_income: DecimalStr
    trading_fees: DecimalStr = Field(description="Phí mua/bán (đã nằm trong giá vốn và tiền bán).")
    other_fees: DecimalStr
    taxes: DecimalStr
    cash: DecimalStr | None = Field(default=None, description="Chỉ khi theo dõi tiền mặt.")
    net_deposits: DecimalStr | None = Field(
        default=None, description="Nộp trừ rút; chỉ khi theo dõi tiền mặt."
    )
    nav: DecimalStr | None = Field(
        default=None, description="Giá trị cổ phiếu + cổ tức phải thu (+ tiền mặt nếu theo dõi)."
    )
    total_pl: DecimalStr | None = Field(
        default=None,
        description="Chưa thực hiện + đã thực hiện + cổ tức + lãi tiền gửi − phí khác.",
    )
    partial: bool = Field(default=False, description="Có mã đang nắm chưa có giá.")
    missing_prices: list[Ticker] = Field(default_factory=list)


class AggregateExclusion(ContractModel):
    ticker: Ticker
    reason: str


class PortfolioMetric(ContractModel):
    """A fundamental ratio of the whole portfolio, weighted by market value (not a
    :class:`Metric`: it has no ticker and no reporting period of its own)."""

    metric_id: str = Field(description="Ví dụ 'portfolio.pe_weighted'.")
    label_vi: str
    value: DecimalStr | None = Field(description="null khi không mã nào tính được.")
    unit: Unit
    formula: str
    coverage_pct: float | None = Field(
        default=None, description="Phần trăm giá trị danh mục nằm trong phép tính."
    )
    included: list[Ticker] = Field(default_factory=list)
    excluded: list[AggregateExclusion] = Field(default_factory=list)
    sources: list[SourceRef] = Field(
        default_factory=list,
        description="ComputedSource: input_fact_ids là id các chỉ số của từng mã đã dùng.",
    )
    notes: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _empty_iff_null(self) -> Self:
        if (self.value is None) != (not self.included):
            msg = "value phải là null khi và chỉ khi không có mã nào được tính"
            raise ValueError(msg)
        return self


class PortfolioView(ContractModel):
    portfolio: Portfolio
    holdings: list[Holding]
    closed: list[ClosedPosition] = Field(default_factory=list)
    totals: PortfolioTotals
    aggregates: list[PortfolioMetric] = Field(default_factory=list)
    transaction_count: int = Field(ge=0)
    notes: list[str] = Field(default_factory=list)


# --------------------------------------------------------------------------------------------
# Performance (NAV, time-weighted return, money-weighted return)
# --------------------------------------------------------------------------------------------

MONTH_PATTERN = r"^\d{4}-(0[1-9]|1[0-2])$"


class NavPoint(ContractModel):
    date: dt.date = Field(description="Một phiên có giá đóng cửa.")
    nav: DecimalStr | None = Field(
        description="Giá trị tài sản ròng cuối phiên; null khi có mã đang nắm chưa có giá."
    )
    flow_in: DecimalStr = Field(description="Vốn đưa vào danh mục trong phiên (≥ 0).")
    flow_out: DecimalStr = Field(description="Vốn rút ra khỏi danh mục trong phiên (≥ 0).")
    net_invested: DecimalStr = Field(description="Vốn đưa vào trừ vốn rút ra, luỹ kế từ đầu.")
    twr_pct: float | None = Field(
        default=None, description="Lợi suất theo thời gian luỹ kế từ đầu khoảng, %."
    )
    carried: list[Ticker] = Field(
        default_factory=list,
        description="Mã không có phiên hôm đó, tính theo giá đóng cửa gần nhất trước đó.",
    )


class MonthReturn(ContractModel):
    month: Annotated[str, StringConstraints(pattern=MONTH_PATTERN)]
    return_pct: float | None = None
    partial: bool = Field(
        default=False, description="Tháng không được tính trọn (đầu/cuối khoảng, thiếu giá)."
    )


class PerformanceView(ContractModel):
    portfolio_id: PortfolioId
    start: dt.date | None = Field(default=None, description="Phiên đầu tiên của chuỗi.")
    end: dt.date | None = Field(default=None, description="Phiên cuối cùng có giá.")
    points: list[NavPoint] = Field(default_factory=list)
    nav_start: DecimalStr | None = Field(
        default=None, description="NAV trước khoảng (cuối phiên liền trước); 0 khi bắt đầu từ sổ."
    )
    nav_end: DecimalStr | None = None
    flow_in: DecimalStr = Field(description="Tổng vốn đưa vào trong khoảng.")
    flow_out: DecimalStr = Field(description="Tổng vốn rút ra trong khoảng.")
    profit: DecimalStr | None = Field(
        default=None, description="NAV cuối − NAV đầu − vốn vào + vốn ra."
    )
    twr_pct: float | None = Field(default=None, description="Lợi suất theo thời gian (TWR), %.")
    twr_annualized_pct: float | None = Field(
        default=None, description="TWR năm hoá; chỉ khi khoảng dài từ một năm."
    )
    xirr_pct: float | None = Field(
        default=None, description="Lợi suất theo dòng tiền (XIRR), năm hoá, %."
    )
    months: list[MonthReturn] = Field(default_factory=list)
    missing_prices: list[Ticker] = Field(
        default_factory=list, description="Mã thiếu giá ở một số phiên đang nắm."
    )
    warnings: list[str] = Field(
        default_factory=list, description="Điểm nên kiểm tra lại trong sổ (sự kiện quyền...)."
    )
    notes: list[str] = Field(default_factory=list)


class TickerPosition(ContractModel):
    """One portfolio's position in a ticker, for the company screen."""

    portfolio_id: PortfolioId
    portfolio_name: str
    quantity: int = Field(ge=0)
    pending_quantity: int = Field(default=0, ge=0)
    avg_cost: DecimalStr
    cost_value: DecimalStr
    market_value: DecimalStr | None = None
    unrealized_pl: DecimalStr | None = None
    unrealized_pct: float | None = None
    realized_pl: DecimalStr
    dividend_income: DecimalStr
    price_date: dt.date | None = None


# --------------------------------------------------------------------------------------------
# Importing statements (DNSE Excel exports, the spinxstock CSV)
# --------------------------------------------------------------------------------------------

SHA256_PATTERN = r"^[0-9a-f]{64}$"
MAX_IMPORT_ROWS = 20_000


class StatementParser(StrEnum):
    DNSE_ORDERS = "dnse_orders"  # EntradeX: Báo cáo lịch sử lệnh
    DNSE_CASH = "dnse_cash"  # EntradeX: Giao dịch tiền
    SPINX_CSV = "spinx_csv"  # spinxstock's own export


STATEMENT_LABELS: dict[StatementParser, str] = {
    StatementParser.DNSE_ORDERS: "DNSE – lịch sử lệnh",
    StatementParser.DNSE_CASH: "DNSE – giao dịch tiền",
    StatementParser.SPINX_CSV: "CSV của spinxstock",
}


class ImportRowStatus(StrEnum):
    NEW = "new"
    DUPLICATE = "duplicate"  # already in the ledger (or earlier in the same file)
    SKIPPED = "skipped"  # deliberately not imported, or a line the parser does not know
    ERROR = "error"  # looks like a transaction but cannot be read safely


class StatementPreviewRequest(ContractModel):
    path: str = Field(
        min_length=1, max_length=4096, description="Đường dẫn tuyệt đối tới file .xlsx/.csv."
    )


class TransactionDraft(TransactionInput):
    """A transaction read from a statement, not yet in the ledger (an output model of its own,
    so that :class:`TransactionInput` keeps its input schema)."""


class ImportRow(ContractModel):
    row_no: int = Field(ge=1, description="Số dòng trong file (dòng của Excel, hoặc của CSV).")
    status: ImportRowStatus
    transaction: TransactionDraft | None = None
    source_text: str | None = Field(
        default=None, max_length=500, description="Nội dung dòng trên sao kê, để đối chiếu."
    )
    message: str | None = None


class StatementPreview(ContractModel):
    parser: StatementParser
    parser_label: str
    file_name: str
    file_sha256: Annotated[str, StringConstraints(pattern=SHA256_PATTERN)]
    period_start: dt.date | None = None
    period_end: dt.date | None = None
    rows: list[ImportRow]
    new_count: int = Field(ge=0)
    duplicate_count: int = Field(ge=0)
    skipped_count: int = Field(ge=0)
    error_count: int = Field(ge=0)
    warnings: list[str] = Field(default_factory=list)


class StatementCommitRequest(ContractModel):
    path: str = Field(min_length=1, max_length=4096)
    file_sha256: Annotated[str, StringConstraints(pattern=SHA256_PATTERN)] = Field(
        description="Mã băm từ bước xem trước: file đổi thì không nhập."
    )
    accept_rows: list[Annotated[int, Field(ge=1)]] = Field(
        max_length=MAX_IMPORT_ROWS, description="Các dòng 'mới' người dùng chọn nhập."
    )


class StatementCommitResult(ContractModel):
    import_id: str | None = Field(default=None, description="null khi không có dòng nào được nhập.")
    added: int = Field(ge=0)
    skipped: int = Field(ge=0, description="Dòng được chọn nhưng không còn là 'mới'.")
