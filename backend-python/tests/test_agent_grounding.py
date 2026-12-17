"""Number formatting/parsing, the citation registry, calc, and the grounding check."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest

from spinx_backend.agent.calc import CalcError, evaluate
from spinx_backend.agent.citations import CitationRegistry
from spinx_backend.agent.grounding import check_grounding, repair_prompt, split_sections
from spinx_backend.agent.numbers import (
    Kind,
    Quantity,
    find_numbers,
    format_money,
    format_quantity,
    matches,
    to_quantity,
)
from spinx_backend.contracts.common import ApiSource, ComputedSource, DocumentSource
from spinx_backend.contracts.financials import Unit

DOC = "a" * 64


def _doc(page: int = 3) -> DocumentSource:
    return DocumentSource(document_id=DOC, file_name="ABC_2025.pdf", period="2025FY", page=page)


# ------------------------------------------------------------------------------ numbers


@pytest.mark.parametrize(
    ("value", "text"),
    [
        ("138855123456789", "138.855 tỷ đồng"),
        ("5432123456789", "5.432,1 tỷ đồng"),
        ("50000000000", "50,00 tỷ đồng"),
        ("12345678", "12,3 triệu đồng"),
        ("-2500000000000", "-2.500,0 tỷ đồng"),
        ("950000", "950.000 đồng"),
    ],
)
def test_format_money(value: str, text: str) -> None:
    assert format_money(Decimal(value)) == text


def test_ratio_is_shown_as_percent() -> None:
    q = to_quantity(Decimal("0.1234"), Unit.RATIO)
    assert q == Quantity(Decimal("12.3400"), Kind.PERCENT)
    assert format_quantity(q) == "12,34%"
    assert format_quantity(to_quantity(Decimal("10.5"), Unit.TIMES)) == "10,50 lần"
    assert format_quantity(to_quantity(Decimal("1234.6"), Unit.VND_PER_SHARE)) == "1.235 đồng/cp"


def test_find_numbers_skips_periods_citations_and_markers() -> None:
    text = (
        "1. Doanh thu năm 2025 đạt 138.855 tỷ đồng [^c3], tăng 12,3% so với 2024FY; "
        "Q3/2025 tỷ lệ nợ 45,2%. Mã số 270 ngày 31/12/2025, 3 quý liên tiếp."
    )
    found = [(w.text, w.kind) for w in find_numbers(text)]
    assert found == [
        ("138.855 tỷ đồng", Kind.MONEY),
        ("12,3%", Kind.PERCENT),
        ("45,2%", Kind.PERCENT),
    ]


def test_matching_respects_written_precision() -> None:
    revenue = Quantity(Decimal("138855123456789"), Kind.MONEY)
    (w,) = find_numbers("138.855 tỷ đồng")
    assert matches(w, revenue)
    (w,) = find_numbers("138,9 nghìn tỷ đồng")
    assert matches(w, revenue)
    (w,) = find_numbers("138.900 tỷ đồng")
    assert not matches(w, revenue)
    (w,) = find_numbers("12,35%")
    assert not matches(w, revenue)  # wrong kind


def test_ambiguous_separator_reads_both_ways() -> None:
    (w,) = find_numbers("1.234 cp")
    assert matches(w, Quantity(Decimal(1234), Kind.SHARES))
    (w,) = find_numbers("1.234 lần")
    assert matches(w, Quantity(Decimal("1.234"), Kind.TIMES))
    (w,) = find_numbers("1,234,567.5")
    assert matches(w, Quantity(Decimal("1234567.5"), Kind.PLAIN))


def test_sign_is_carried_by_words() -> None:
    (w,) = find_numbers("giảm 12,30%")
    assert matches(w, Quantity(Decimal("-12.3"), Kind.PERCENT))


# ------------------------------------------------------------------------------ calc


def _registry() -> CitationRegistry:
    reg = CitationRegistry()
    reg.cite_value(
        label="Doanh thu 2024FY", quantity=Quantity(Decimal(100), Kind.MONEY), source=_doc(4)
    )
    reg.cite_value(
        label="Doanh thu 2025FY", quantity=Quantity(Decimal(125), Kind.MONEY), source=_doc(5)
    )
    reg.cite_text(
        label="Nghị quyết", text="Kế hoạch lợi nhuận 2026 là 15.000 tỷ đồng.", source=_doc(9)
    )
    return reg


def test_registry_deduplicates() -> None:
    reg = _registry()
    again = reg.cite_value(
        label="Doanh thu 2024FY", quantity=Quantity(Decimal(100), Kind.MONEY), source=_doc(4)
    )
    assert again == "c1"
    assert len(reg) == 3
    assert [c.id for c in reg.citations(["c3", "c1", "c1", "c99"])] == ["c1", "c3"]


def test_calc_evaluates_over_citations() -> None:
    value, used = evaluate("(c2 - c1) / c1 * 100", _registry())
    assert value == Decimal(25)
    assert used == ["c2", "c1"]
    assert evaluate("max(c1, c2) - abs(-c1)", _registry())[0] == Decimal(25)


@pytest.mark.parametrize(
    "expression",
    [
        "__import__('os').system('x')",
        "c1.real",
        "c1 ** 2",
        "c1 / (c2 - c2 - 0)",
        "c3 * 2",  # a text passage has no single value
        "c42 + 1",
        "x + 1",
        "True + 1",
        "c1 if c2 else 0",
    ],
)
def test_calc_rejects(expression: str) -> None:
    with pytest.raises(CalcError):
        evaluate(expression, _registry())


# ------------------------------------------------------------------------------ grounding

GOOD = """\
## 1. Dữ liệu thực tế
| Chỉ tiêu | 2024FY | 2025FY |
|---|---|---|
| Doanh thu | 100 đồng [^c1] | 125 đồng [^c2] |

- Kế hoạch lợi nhuận 2026: 15.000 tỷ đồng [^c3].

## 2. Phân tích
Doanh thu tăng từ 100 đồng lên 125 đồng; 3 quý liên tiếp cải thiện.

## 3. Rủi ro
Chưa có dữ liệu về nợ vay.
"""


def test_split_sections_and_pass() -> None:
    sections = split_sections(GOOD)
    assert sections is not None
    assert sections.facts.startswith("| Chỉ tiêu")
    assert sections.risks == "Chưa có dữ liệu về nợ vay."
    check = check_grounding(sections, _registry())
    assert check.passed, check.unmatched
    assert check.checked_numbers == 5  # 100, 125, 15.000 tỷ in facts; 100, 125 in analysis


def test_split_sections_needs_all_three_in_order() -> None:
    assert split_sections("## 1. Phân tích\nx\n## 2. Dữ liệu thực tế\ny\n## 3. Rủi ro\nz") is None
    assert split_sections("Doanh thu tăng.") is None
    assert split_sections("## Du lieu thuc te\na\n## Phan tich\nb\n## Rui ro\nc") is not None


def test_grounding_flags_each_problem() -> None:
    text = GOOD.replace("| 125 đồng [^c2] |", "| 126 đồng [^c2] |").replace(
        "- Kế hoạch lợi nhuận 2026: 15.000 tỷ đồng [^c3].",
        "- Lợi nhuận: 125 đồng.\n- Nợ vay: 77 tỷ đồng [^c9].",
    )
    text = text.replace("lên 125 đồng", "lên 130 đồng")
    sections = split_sections(text)
    assert sections is not None
    check = check_grounding(sections, _registry())
    assert not check.passed
    joined = "\n".join(check.unmatched)
    assert "“126 đồng” (Dữ liệu thực tế): không khớp nguồn được trích dẫn" in joined
    assert "“125 đồng” (Dữ liệu thực tế): thiếu trích dẫn" in joined
    assert "[^c9] (Dữ liệu thực tế): không tồn tại" in joined
    assert "“130 đồng” (Phân tích): không có trong dữ liệu đã truy xuất" in joined
    prompt = repair_prompt(check, structure_ok=True)
    assert "126 đồng" in prompt
    assert "calc" in prompt


def test_api_and_computed_sources_are_citable() -> None:
    reg = CitationRegistry()
    api = ApiSource(provider="dnse", dataset="ohlc", fetched_at=dt.datetime.now(dt.UTC))
    c1 = reg.cite_value(
        label="Giá đóng cửa", quantity=Quantity(Decimal(40000), Kind.PER_SHARE), source=api
    )
    c2 = reg.cite_value(
        label="ROE",
        quantity=to_quantity(Decimal("0.25"), Unit.RATIO),
        source=ComputedSource(formula_id="profitability.roe_ttm"),
    )
    sections = split_sections(
        f"## 1. Dữ liệu thực tế\nGiá 40.000 đồng/cp [^{c1}], ROE 25,00% [^{c2}].\n"
        "## 2. Phân tích\nROE 25% cao.\n## 3. Rủi ro\nKhông."
    )
    assert sections is not None
    assert check_grounding(sections, reg).passed
