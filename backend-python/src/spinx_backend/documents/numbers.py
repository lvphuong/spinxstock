"""Vietnamese number and unit parsing for financial statements.

Conventions on Vietnamese BCTC:

* thousands separator ``.`` and decimal comma: ``1.234.567,5``; some English-style documents use
  the opposite (``1,234,567.5``), detected per document with :func:`detect_number_style`;
* negatives in parentheses: ``(36.094.499.132)``; a dash ``-`` means nil (zero);
* the unit is stated once per table: ``Đơn vị tính: VND``, ``Đơn vị: triệu đồng``...

Parsing is strict: anything that does not look like a well-formed amount returns ``None`` and the
cell is reported as unreadable instead of guessed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from enum import StrEnum

from spinx_backend.documents.text import fold


class NumberStyle(StrEnum):
    VN = "vn"  # 1.234.567,89
    EN = "en"  # 1,234,567.89


@dataclass(frozen=True, slots=True)
class ParsedAmount:
    value: Decimal
    text: str  # as printed (after whitespace clean-up)
    is_nil: bool = False  # printed as a dash
    repaired: bool = False  # an unbalanced parenthesis was tolerated


_DASHES = frozenset({"-", "–", "—", "_", "−", "--"})
_SPACE_IN_NUMBER = re.compile(r"(?<=[\d.,])\s+(?=[\d.,])")
_GROUPED = {
    NumberStyle.VN: re.compile(r"^-?\d{1,3}(?:\.\d{3})+(?:,\d+)?$"),
    NumberStyle.EN: re.compile(r"^-?\d{1,3}(?:,\d{3})+(?:\.\d+)?$"),
}
_PLAIN = {
    NumberStyle.VN: re.compile(r"^-?\d+(?:,\d+)?$"),
    NumberStyle.EN: re.compile(r"^-?\d+(?:\.\d+)?$"),
}


def parse_amount(raw: str, style: NumberStyle = NumberStyle.VN) -> ParsedAmount | None:
    """Parse one printed amount. Returns None when the text is not a clean number."""
    text = raw.strip()
    if not text:
        return None
    if text in _DASHES:
        return ParsedAmount(Decimal(0), text, is_nil=True)
    body = _SPACE_IN_NUMBER.sub("", text)
    negative = False
    repaired = False
    if body.startswith("(") and body.endswith(")"):
        negative, body = True, body[1:-1].strip()
    elif body.startswith("("):
        negative, repaired, body = True, True, body[1:].strip()
    elif body.endswith(")") and "(" not in body:
        negative, repaired, body = True, True, body[:-1].strip()
    if body.startswith("-"):
        if negative:
            return None
        negative, body = True, body[1:]
    if not body or not (_GROUPED[style].match(body) or _PLAIN[style].match(body)):
        return None
    thousands, decimal_sep = (".", ",") if style is NumberStyle.VN else (",", ".")
    normalised = body.replace(thousands, "").replace(decimal_sep, ".")
    try:
        value = Decimal(normalised)
    except InvalidOperation:
        return None
    return ParsedAmount(-value if negative else value, text, repaired=repaired)


# Groups of exactly 3 digits joined by '.' with one or more ',' among them (OCR slip).
_OCR_MIXED_GROUPS = re.compile(r"^\(?-?\d{1,3}(?:[.,]\d{3}){2,}\)?$")
_TRAILING_PUNCT = re.compile(r"^(.*\d\)?)[.,]+$")


def parse_table_amount(raw: str, style: NumberStyle = NumberStyle.VN) -> ParsedAmount | None:
    """Like :func:`parse_amount`, plus repairs for OCR slips seen on scanned VND tables.

    * ``3.837.081.314,767`` / ``12.115.004,334.447``: a thousands dot read as a comma. VND
      amounts on statements are integers, so 3-digit groups mixing '.' and ',' are separators;
    * ``4.233.698.718.701.``: stray trailing punctuation.

    Repaired values carry ``repaired=True``; they only become *verified* if an accounting
    identity confirms them.
    """
    text = raw.strip()
    repaired = False
    if style is NumberStyle.VN:
        trailing = _TRAILING_PUNCT.match(text)
        if trailing and parse_amount(text, style) is None:
            text, repaired = trailing.group(1), True
        if _OCR_MIXED_GROUPS.match(text) and "," in text and "." in text:
            text, repaired = text.replace(",", "."), True
    parsed = parse_amount(text, style)
    if parsed is None and style is NumberStyle.VN:
        # A stray separator inside a group ("24.615.031.864.1.40"): accept only if removing
        # exactly one separator gives a well-formed grouped number.
        candidates = {
            text[:i] + text[i + 1 :]
            for i, ch in enumerate(text)
            if ch in ".," and _OCR_MIXED_GROUPS.match(text[:i] + text[i + 1 :])
        }
        if len(candidates) == 1:
            text, repaired = candidates.pop().replace(",", "."), True
            parsed = parse_amount(text, style)
    if parsed is None:
        return None
    if repaired or parsed.repaired:
        return ParsedAmount(parsed.value, raw.strip(), parsed.is_nil, repaired=True)
    return parsed


def is_strong_amount(raw: str, style: NumberStyle = NumberStyle.VN) -> bool:
    """Grouped number (``1.234``), parenthesised amount or dash: what value columns contain.
    Plain digits are excluded so years ('2025'), codes ('110') and notes ('26') don't count."""
    text = raw.strip()
    if text in _DASHES:
        return True
    parsed = parse_table_amount(text, style)
    if parsed is None:
        return False
    core = text.strip("().,").lstrip("-")
    if style is NumberStyle.VN and _OCR_MIXED_GROUPS.match(core):
        core = core.replace(",", ".")
    return bool(_GROUPED[style].match(core)) or (text.startswith("(") and text.endswith(")"))


def looks_like_amount(raw: str, style: NumberStyle = NumberStyle.VN, min_digits: int = 4) -> bool:
    """True for table values (grouped numbers, dashes), false for codes like '110' or notes '5'."""
    parsed = parse_amount(raw, style)
    if parsed is None:
        return False
    if parsed.is_nil:
        return True
    digits = sum(c.isdigit() for c in raw)
    grouped = bool(_GROUPED[style].match(raw.strip().strip("()").lstrip("-")))
    return grouped or digits >= min_digits


def detect_number_style(samples: list[str]) -> NumberStyle:
    """Majority vote over grouped numbers on a page/document; defaults to VN."""
    vn = sum(1 for s in samples if _GROUPED[NumberStyle.VN].match(s.strip().strip("()")))
    en = sum(1 for s in samples if _GROUPED[NumberStyle.EN].match(s.strip().strip("()")))
    return NumberStyle.EN if en > vn else NumberStyle.VN


@dataclass(frozen=True, slots=True)
class UnitScale:
    multiplier: Decimal  # factor to VND
    label: str  # as printed, e.g. "triệu đồng"


_UNIT_WORDS: tuple[tuple[tuple[str, ...], int], ...] = (
    (("ty dong", "ty vnd", "ty d", "ty"), 1_000_000_000),
    (("trieu dong", "trieu vnd", "trieu d", "tr dong", "trd", "trieu"), 1_000_000),
    (("nghin dong", "ngan dong", "nghin vnd", "ngan vnd", "nghin d", "ngan d"), 1_000),
    (("vnd", "dong", "vnd dong", "d"), 1),
)
_UNIT_PREFIX = re.compile(
    r"\b(?:d\w?n\s?v\w(?:\s*t\w{0,2}nh)?|dvt|unit)\b\s*(?P<rest>.*)$"  # "Đơn vị", OCR "Don vj"
)
# OCR-tolerant unit words, as printed in column headers ("triçu dông" = triệu đồng).
_UNIT_FUZZY: tuple[tuple[re.Pattern[str], int, str], ...] = (
    (re.compile(r"^t\w?y\s*(?:d\w{0,2}ng|vnd|d)?\b"), 1_000_000_000, "tỷ đồng"),
    (re.compile(r"^tr\w{0,3}u\s*(?:d\w{0,2}ng|vnd|d)?\b|^trd\b"), 1_000_000, "triệu đồng"),
    (re.compile(r"^ng\w{0,3}n\s*(?:d\w{0,2}ng|vnd|d)\b"), 1_000, "nghìn đồng"),
    (re.compile(r"^(?:vnd|dong|d)\b"), 1, "VND"),
)


def detect_unit_words(text: str) -> UnitScale | None:
    """Unit words alone, e.g. a column header 'triệu đồng' / 'VND' (OCR-tolerant)."""
    folded = fold(text)
    for start in [0] + [m.end() for m in re.finditer(r"\s+", folded)]:
        rest = folded[start:]
        for pattern, multiplier, label in _UNIT_FUZZY:
            if pattern.match(rest) and (multiplier != 1 or rest.startswith("vnd")):
                return UnitScale(Decimal(multiplier), label)
    return None


def detect_unit(text: str) -> UnitScale | None:
    """Find 'Đơn vị (tính): ...' in a line and return its scale to VND."""
    folded = fold(text)
    match = _UNIT_PREFIX.search(folded)
    if match is None:
        return None
    rest = match.group("rest")
    label = text.split(":", 1)[-1].strip() if ":" in text else rest
    for words, multiplier in _UNIT_WORDS:
        for word in words:
            if rest == word or rest.startswith(f"{word} "):
                return UnitScale(Decimal(multiplier), label)
    for pattern, multiplier, _ in _UNIT_FUZZY:
        if pattern.match(rest):
            return UnitScale(Decimal(multiplier), label)
    return None


def scale_to_vnd(amount: ParsedAmount, unit: UnitScale | None) -> Decimal:
    if unit is None:
        return amount.value
    return amount.value * unit.multiplier
