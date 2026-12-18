"""Shared contract primitives: identifiers, money, periods, errors and data provenance.

Conventions (see docs/ipc-protocol.md):
- JSON field names are snake_case in Python, Rust and TypeScript alike.
- Money is a decimal *string* in VND. JavaScript numbers lose precision above 2^53, and the total
  assets of the largest Vietnamese banks are already within an order of magnitude of that.
- A missing number is ``value: null`` together with ``status: "missing"``; the UI renders it as
  "Chưa có dữ liệu". Nothing is ever back-filled with a guess.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    JsonValue,
    PlainSerializer,
    StringConstraints,
    WithJsonSchema,
)


class ContractModel(BaseModel):
    """Base class of every model that crosses the process boundary."""

    model_config = ConfigDict(
        extra="forbid",
        # Output schemas mark defaulted fields as required: the producer always emits them,
        # and code generators (typify, json-schema-to-typescript) then type them as non-optional.
        json_schema_serialization_defaults_required=True,
    )


# --------------------------------------------------------------------------------------------
# Identifiers
# --------------------------------------------------------------------------------------------

TICKER_PATTERN = r"^[A-Z0-9]{3,10}$"

Ticker = Annotated[
    str,
    StringConstraints(pattern=TICKER_PATTERN),
    Field(description="Mã chứng khoán viết hoa, ví dụ FPT, HPG, VCB."),
]

Sha256Hex = Annotated[
    str,
    StringConstraints(pattern=r"^[0-9a-f]{64}$"),
    Field(description="SHA-256 (hex thường) của nội dung file; dùng làm document_id."),
]

PERIOD_PATTERN = r"^\d{4}(Q[1-4]|H[12]|9M|FY)$"

PeriodId = Annotated[
    str,
    StringConstraints(pattern=PERIOD_PATTERN),
    Field(
        description=(
            "Kỳ báo cáo theo năm tài chính: 2025Q3 (quý 3), 2025H1 (bán niên), 20259M (lũy kế "
            "9 tháng), 2025FY (cả năm). Năm là năm tài chính chứa ngày kết thúc kỳ."
        ),
    ),
]


class Exchange(StrEnum):
    HOSE = "HOSE"
    HNX = "HNX"
    UPCOM = "UPCOM"


class PeriodType(StrEnum):
    QUARTER = "Q"
    HALF = "H"
    NINE_MONTHS = "9M"
    FULL_YEAR = "FY"


_PERIOD_RE = re.compile(r"^(?P<year>\d{4})(?P<kind>Q(?P<q>[1-4])|H(?P<h>[12])|9M|FY)$")


@dataclass(frozen=True, slots=True)
class Period:
    """Parsed form of a :data:`PeriodId` (Python-side helper, not a wire type)."""

    fiscal_year: int
    period_type: PeriodType
    index: int | None = None  # quarter 1-4 or half 1-2

    @classmethod
    def parse(cls, value: str) -> Period:
        match = _PERIOD_RE.fullmatch(value)
        if match is None:
            msg = (
                f"Kỳ báo cáo không hợp lệ: {value!r} (ví dụ hợp lệ: 2025Q3, 2025H1, 20259M, 2025FY)"
            )
            raise ValueError(msg)
        year = int(match["year"])
        if match["q"]:
            return cls(year, PeriodType.QUARTER, int(match["q"]))
        if match["h"]:
            return cls(year, PeriodType.HALF, int(match["h"]))
        if match["kind"] == "9M":
            return cls(year, PeriodType.NINE_MONTHS)
        return cls(year, PeriodType.FULL_YEAR)

    @property
    def end_order(self) -> tuple[int, int]:
        """Chronological sort key of the period's end: (fiscal year, month of the fiscal year
        it ends in). Q1 < H1 = Q2 < 9M = Q3 < FY = H2 = Q4; periods ending together tie."""
        match self.period_type:
            case PeriodType.QUARTER:
                month = 3 * (self.index or 1)
            case PeriodType.HALF:
                month = 6 * (self.index or 1)
            case PeriodType.NINE_MONTHS:
                month = 9
            case PeriodType.FULL_YEAR:
                month = 12
        return (self.fiscal_year, month)

    @property
    def id(self) -> str:
        match self.period_type:
            case PeriodType.QUARTER:
                return f"{self.fiscal_year}Q{self.index}"
            case PeriodType.HALF:
                return f"{self.fiscal_year}H{self.index}"
            case PeriodType.NINE_MONTHS:
                return f"{self.fiscal_year}9M"
            case PeriodType.FULL_YEAR:
                return f"{self.fiscal_year}FY"


# --------------------------------------------------------------------------------------------
# Money
# --------------------------------------------------------------------------------------------

DECIMAL_PATTERN = r"^-?\d+(\.\d+)?$"


def _coerce_decimal(value: object) -> object:
    """Accept str/int/Decimal; reject float so binary rounding never sneaks into money."""
    if isinstance(value, bool):
        msg = "Giá trị tiền tệ không được là boolean"
        raise ValueError(msg)
    if isinstance(value, float):
        msg = "Giá trị tiền tệ phải là chuỗi thập phân hoặc số nguyên, không dùng float"
        raise ValueError(msg)
    if isinstance(value, str):
        if not re.fullmatch(DECIMAL_PATTERN, value):
            msg = f"Chuỗi thập phân không hợp lệ: {value!r}"
            raise ValueError(msg)
        try:
            return Decimal(value)
        except InvalidOperation as exc:  # pragma: no cover - guarded by the regex
            raise ValueError(str(exc)) from exc
    return value


def _format_decimal(value: Decimal) -> str:
    text = format(value, "f")
    return "0" if text in {"-0", "-0.0"} else text


DecimalStr = Annotated[
    Decimal,
    BeforeValidator(_coerce_decimal),
    PlainSerializer(_format_decimal, return_type=str, when_used="json"),
    WithJsonSchema(
        {
            "type": "string",
            "pattern": DECIMAL_PATTERN,
            "description": (
                "Số thập phân dạng chuỗi, không dùng ký hiệu mũ. Tiền tệ luôn tính bằng VND."
            ),
        }
    ),
]


# --------------------------------------------------------------------------------------------
# Errors
# --------------------------------------------------------------------------------------------


class ErrorCode(StrEnum):
    AUTH_INVALID = "AUTH_INVALID"
    FORBIDDEN = "FORBIDDEN"  # signed in, but the role does not allow it (team server)
    PROTOCOL_MISMATCH = "PROTOCOL_MISMATCH"
    VALIDATION_ERROR = "VALIDATION_ERROR"
    NOT_FOUND = "NOT_FOUND"
    TASK_FINISHED = "TASK_FINISHED"
    NOT_IMPLEMENTED = "NOT_IMPLEMENTED"
    PROVIDER_UNAVAILABLE = "PROVIDER_UNAVAILABLE"
    RATE_LIMITED = "RATE_LIMITED"
    DATA_MISSING = "DATA_MISSING"
    BACKEND_UNAVAILABLE = "BACKEND_UNAVAILABLE"
    STREAM_INTERRUPTED = "STREAM_INTERRUPTED"
    INTERNAL = "INTERNAL"


class ErrorBody(ContractModel):
    """Error shape shared by HTTP responses, failed runs and Tauri command errors."""

    code: ErrorCode
    message: str = Field(description="Thông báo cho người dùng (tiếng Việt).")
    detail: str | None = Field(default=None, description="Chi tiết kỹ thuật cho log/debug.")
    retryable: bool = False


# --------------------------------------------------------------------------------------------
# Provenance (mandatory citation)
# --------------------------------------------------------------------------------------------


class DocumentSource(ContractModel):
    """A value read from an uploaded document (BCTC PDF/Excel, annual report, AGM resolution)."""

    kind: Literal["document"] = "document"
    document_id: Sha256Hex
    file_name: str
    period: PeriodId | None = None
    page: int = Field(ge=1, description="Trang vật lý trong file, đếm từ 1.")
    printed_page: str | None = Field(
        default=None, description="Số trang in trên báo cáo, nếu khác."
    )
    table_id: str | None = None
    cell: str | None = Field(default=None, description="Vị trí ô, ví dụ 'Mã số 270 / Số cuối kỳ'.")
    excerpt: str | None = Field(default=None, max_length=500)


class ApiSource(ContractModel):
    """A value fetched from a market-data provider."""

    kind: Literal["api"] = "api"
    provider: str = Field(description="Tên adapter, ví dụ 'dnse'.")
    dataset: str = Field(description="Tập dữ liệu, ví dụ 'income_statement'.")
    upstream: str | None = Field(
        default=None, description="Nguồn gốc phía sau adapter: KBS, VCI..."
    )
    fetched_at: datetime
    params: dict[str, JsonValue] = Field(default_factory=dict)


class ComputedSource(ContractModel):
    """A value computed by the analytics engine from other facts (never by the LLM)."""

    kind: Literal["computed"] = "computed"
    formula_id: str = Field(description="Mã công thức trong engine, ví dụ 'ratio.roe_ttm'.")
    input_fact_ids: list[str] = Field(default_factory=list)
    description: str | None = None


SourceRef = Annotated[
    DocumentSource | ApiSource | ComputedSource,
    Field(discriminator="kind"),
]


class VerificationStatus(StrEnum):
    VERIFIED = "verified"  # passed accounting-identity / cross-source checks
    # extracted, but no identity confirms it (EPS, "trong đó" lines...). Usable in calculations;
    # a metric with any unverified input is itself marked unverified.
    UNVERIFIED = "unverified"
    CONFLICT = "conflict"  # sources disagree beyond tolerance
    MISSING = "missing"  # no data: rendered as "Chưa có dữ liệu"


class LogLevel(StrEnum):
    DEBUG = "DEBUG"
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"
