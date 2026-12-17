"""Vietnamese number formatting (what the agent is shown) and parsing (what it wrote).

Display follows Vietnamese convention: "." groups thousands, "," marks decimals, money in
"tỷ đồng" / "triệu đồng". Parsing is lenient: a model may still write English separators, so an
ambiguous token ("1.234", "1,234") yields both readings and matches if either does. Every parsed
number carries the precision it was written with, so "138.855 tỷ" matches 138 855 123 456 789
VND (rounded to the tỷ) but not 138 900 tỷ.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum

from spinx_backend.contracts.financials import Unit


class Kind(StrEnum):
    MONEY = "money"  # VND
    PER_SHARE = "per_share"  # VND / share
    PERCENT = "percent"  # 12.34 means 12.34 %
    TIMES = "times"
    SHARES = "shares"
    DAYS = "days"
    PLAIN = "plain"  # no unit known: compatible with every kind


@dataclass(frozen=True, slots=True)
class Quantity:
    value: Decimal
    kind: Kind


@dataclass(frozen=True, slots=True)
class Written:
    """A number found in model output: candidate readings, each with its rounding tolerance."""

    text: str
    readings: tuple[tuple[Decimal, Decimal], ...]  # (value in base units, tolerance)
    kind: Kind
    start: int


SCALES: dict[str, int] = {
    "nghìn tỷ": 10**12,
    "ngàn tỷ": 10**12,
    "tỷ": 10**9,
    "triệu": 10**6,
    "nghìn": 10**3,
    "ngàn": 10**3,
}


def group_vn(value: Decimal, decimals: int) -> str:
    quantum = Decimal(1).scaleb(-decimals)
    rounded = value.quantize(quantum, rounding=ROUND_HALF_UP)
    sign = "-" if rounded < 0 else ""
    integer, _, fraction = f"{abs(rounded):f}".partition(".")
    grouped = f"{int(integer):,}".replace(",", ".")
    return f"{sign}{grouped},{fraction}" if decimals > 0 and fraction else f"{sign}{grouped}"


def format_money(value: Decimal) -> str:
    magnitude = abs(value)
    if magnitude >= 10**9:
        decimals = 2 if magnitude < 10**11 else 1 if magnitude < 10**13 else 0
        return f"{group_vn(value / 10**9, decimals)} tỷ đồng"
    if magnitude >= 10**6:
        return f"{group_vn(value / 10**6, 1)} triệu đồng"
    return f"{group_vn(value, 0)} đồng"


def to_quantity(value: Decimal, unit: Unit | str) -> Quantity:
    """Canonical quantity for a stored value (ratios become percentages)."""
    match Unit(unit):
        case Unit.VND:
            return Quantity(value, Kind.MONEY)
        case Unit.VND_PER_SHARE:
            return Quantity(value, Kind.PER_SHARE)
        case Unit.SHARES:
            return Quantity(value, Kind.SHARES)
        case Unit.RATIO:
            return Quantity(value * 100, Kind.PERCENT)
        case Unit.PERCENT:
            return Quantity(value, Kind.PERCENT)
        case Unit.TIMES:
            return Quantity(value, Kind.TIMES)
        case Unit.DAYS:
            return Quantity(value, Kind.DAYS)


def format_quantity(q: Quantity) -> str:
    match q.kind:
        case Kind.MONEY:
            return format_money(q.value)
        case Kind.PER_SHARE:
            return f"{group_vn(q.value, 0)} đồng/cp"
        case Kind.SHARES:
            return f"{group_vn(q.value, 0)} cp"
        case Kind.PERCENT:
            return f"{group_vn(q.value, 2)}%"
        case Kind.TIMES:
            return f"{group_vn(q.value, 2)} lần"
        case Kind.DAYS:
            return f"{group_vn(q.value, 1)} ngày"
        case Kind.PLAIN:
            decimals = 0 if q.value == q.value.to_integral_value() else 2
            return group_vn(q.value, decimals)


# ------------------------------------------------------------------------------ parsing

_NUMBER = re.compile(
    r"(?<![\w.,/^-])(?P<sign>[-−+])?(?P<num>\d{1,3}(?:[.,]\d{3})+(?:[.,]\d+)?|\d+(?:[.,]\d+)?)"
    r"(?![\w/])(?:\s?(?P<pct>%))?"
    r"(?:\s*(?P<scale>nghìn tỷ|ngàn tỷ|tỷ|triệu|nghìn|ngàn)(?!\s*(?:lệ|suất|trọng|giá)\b))?"
    r"(?:\s*(?P<unit>đồng/cp|đồng/cổ phiếu|đồng|VNĐ|VND|đ\b|lần|cổ phiếu|cp\b|ngày|x\b))?",
    re.IGNORECASE,
)
# things that look like numbers but are periods, dates, citations or list markers
_MASKS = (
    re.compile(r"\[\^c\d+\]"),
    re.compile(r"\b(?:Q[1-4]|H[12]|[69]M)\s?[/.-]?\s?\d{4}\b", re.IGNORECASE),
    re.compile(r"\b\d{4}\s?(?:FY|Q[1-4]|H[12]|[69]M)\b", re.IGNORECASE),
    re.compile(r"\b\d{1,2}/\d{1,2}/\d{4}\b"),
    re.compile(r"\b\d{1,2}/\d{4}\b"),
    re.compile(r"\b(?:quý|năm|tháng|ngày|kỳ|giai đoạn)\s+\d{1,4}(?:\s*[-–]\s*\d{1,4})?\b", re.I),
    re.compile(r"^\s*(?:#+\s*)?\d+[.)]\s", re.MULTILINE),
    re.compile(r"\b(?:mã số|mã|số hiệu|thông tư|TT|điều|khoản)\s*\d+[\w/-]*", re.IGNORECASE),
)


def _readings(num: str) -> list[tuple[Decimal, int]]:
    """(value, decimals) for each plausible reading of a separator-formatted number."""
    dots, commas = num.count("."), num.count(",")
    if dots and commas:
        if num.rfind(",") > num.rfind("."):  # 1.234.567,89
            integer, fraction = num.replace(".", "").split(",")
        else:  # 1,234,567.89
            integer, fraction = num.replace(",", "").split(".")
        return [(Decimal(f"{integer}.{fraction}"), len(fraction))]
    sep = "." if dots else "," if commas else ""
    if not sep:
        return [(Decimal(num), 0)]
    parts = num.split(sep)
    grouped = all(len(p) == 3 for p in parts[1:])
    if len(parts) > 2:
        return [(Decimal("".join(parts)), 0)] if grouped else []
    as_decimal = (Decimal(f"{parts[0]}.{parts[1]}"), len(parts[1]))
    if grouped:  # "1.234": thousands in Vietnamese, decimals in English
        return [(Decimal("".join(parts)), 0), as_decimal]
    return [as_decimal]


def _kind(pct: str | None, scale: str | None, unit: str | None) -> Kind:
    unit = (unit or "").lower()
    if pct:
        return Kind.PERCENT
    if unit in ("đồng/cp", "đồng/cổ phiếu"):
        return Kind.PER_SHARE
    if unit in ("đồng", "vnđ", "vnd", "đ"):
        return Kind.MONEY
    if unit in ("lần", "x"):
        return Kind.TIMES
    if unit in ("cổ phiếu", "cp"):
        return Kind.SHARES
    if unit == "ngày":
        return Kind.DAYS
    return Kind.MONEY if scale and scale.lower().endswith(("tỷ", "triệu")) else Kind.PLAIN


def mask(text: str) -> str:
    for pattern in _MASKS:
        text = pattern.sub(lambda m: " " * len(m.group(0)), text)
    return text


def find_numbers(text: str, *, keep_small_plain: bool = False) -> list[Written]:
    """Numbers worth checking in ``text``. Plain integers below 1000 with no unit (counts,
    ordinals) and years are skipped unless ``keep_small_plain``."""
    out: list[Written] = []
    for m in _NUMBER.finditer(mask(text)):
        num = m["num"]
        kind = _kind(m["pct"], m["scale"], m["unit"])
        scale = SCALES.get((m["scale"] or "").lower(), 1)
        readings = _readings(num)
        if not readings:
            continue
        plain_int = kind is Kind.PLAIN and scale == 1 and num.isdigit()
        if plain_int and not keep_small_plain and (int(num) < 1000 or 1900 <= int(num) <= 2100):
            continue
        sign = -1 if m["sign"] in ("-", "−") else 1
        out.append(
            Written(
                text=m.group(0).strip(),
                readings=tuple(
                    (sign * value * scale, Decimal(5).scaleb(-decimals - 1) * scale)
                    for value, decimals in readings
                ),
                kind=kind,
                start=m.start(),
            )
        )
    return out


def compatible(written: Kind, stored: Kind) -> bool:
    return written is stored or Kind.PLAIN in (written, stored)


def matches(written: Written, quantity: Quantity) -> bool:
    """Equal within the precision the number was written with (sign ignored: the text often
    says "giảm 12,3%" for -12.3 %)."""
    if not compatible(written.kind, quantity.kind):
        return False
    target = abs(quantity.value)
    for value, tolerance in written.readings:
        slack = max(tolerance * Decimal("1.000001"), target * Decimal("0.000001"))
        if abs(abs(value) - target) <= slack:
            return True
    return False
