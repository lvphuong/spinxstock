from __future__ import annotations

from decimal import Decimal

from spinx_backend.contracts.financials import StatementType
from spinx_backend.documents.layout import TextBox
from spinx_backend.documents.numbers import NumberStyle
from spinx_backend.documents.statements import (
    PageTable,
    extract_page_table,
    split_merged_amounts,
)
from tests.pagebuilder import (
    CODE_X,
    ROW_STEP,
    VALUE_RIGHT,
    Row,
    amount_box,
    box,
    make_page,
    statement_page,
    text_box,
)
from tests.synthetic_report import BALANCE_SHEET


def _table(rows: list[Row], *, extra: list[TextBox] | None = None, **kwargs: object) -> PageTable:
    page = statement_page(
        3,
        title="BẢNG CÂN ĐỐI KẾ TOÁN HỢP NHẤT",
        subtitle="Tại ngày 31 tháng 12 năm 2025",
        headers=("31/12/2025", "31/12/2024"),
        rows=rows,
        **kwargs,  # type: ignore[arg-type]
    )
    if extra:
        page = make_page(page.page_number, [*page.boxes, *extra])
    table = extract_page_table(page)
    assert table is not None
    return table


def _values(table: PageTable) -> dict[str | None, list[Decimal | None]]:
    return {
        r.code: [c.amount.value if c and c.amount else None for c in r.cells] for r in table.rows
    }


def test_extracts_codes_notes_labels_and_values() -> None:
    table = _table(BALANCE_SHEET)
    assert table.statement_type is StatementType.BALANCE_SHEET
    assert table.has_code_column
    assert table.unit is not None
    assert table.unit.multiplier == 1
    assert "31/12/2025" in table.columns[0].header
    assert "31/12/2024" in table.columns[1].header
    assert [r.code for r in table.rows] == [r[0] for r in BALANCE_SHEET]
    by_code = {r.code: r for r in table.rows}
    assert by_code["110"].note == "5"
    assert by_code["110"].label == "I. Tiền và các khoản tương đương tiền"
    values = _values(table)
    assert values["137"] == [Decimal(-50_000_000), Decimal(-30_000_000)]
    assert values["440"] == [Decimal(1_500_000_000), Decimal(1_200_000_000)]


def test_split_merged_amounts() -> None:
    style = NumberStyle.VN
    spaced = box(300, 500, 100, "13.043.632.833.797 11.069.666.417.819")
    glued = box(300, 500, 100, "(14.607.166.041.086)(23.862.760.654.722)")
    mixed = box(300, 560, 100, "(19.628.606) (12.056.055)(51.400.505)")
    assert [b.text for b in split_merged_amounts([spaced], style)] == [
        "13.043.632.833.797",
        "11.069.666.417.819",
    ]
    assert [b.text for b in split_merged_amounts([glued], style)] == [
        "(14.607.166.041.086)",
        "(23.862.760.654.722)",
    ]
    assert len(split_merged_amounts([mixed], style)) == 3
    parts = split_merged_amounts([spaced], style)
    assert parts[0].x1 <= parts[1].x0  # split by character position
    ambiguous = box(300, 400, 100, "1.2342.345")
    assert split_merged_amounts([ambiguous], style) == [ambiguous]


def test_ocr_noise_in_printed_codes() -> None:
    rows: list[Row] = [
        ("130", "III. Các khoản phải thu ngắn hạn", None, "60.000", "40.000"),
        ("131", "1. Phải thu ngắn hạn của khách hàng", None, "10.000", "10.000"),
        ("1.35", "2. Phải thu về cho vay ngắn hạn", None, "20.000", "10.000"),
        ("23-4", "3. Súc vật nuôi giai đoạn trưởng thành", None, "30.000", "20.000"),
    ]
    assert [r.code for r in _table(rows).rows] == ["130", "131", "135", "234"]


def test_code_glued_to_the_label() -> None:
    y = 165 + 3 * ROW_STEP
    label = "Ảnh hưởng của thay đổi tỷ giá quy đổi ngoại tệ61"
    glued = [
        box(72, CODE_X[1], y, label),
        amount_box("(10.741.525)", VALUE_RIGHT[0], y),
        amount_box("(75.687.079)", VALUE_RIGHT[1], y),
    ]
    rows: list[Row] = [
        ("40", "Lưu chuyển tiền thuần từ hoạt động tài chính", None, "(1.000)", "(2.000)"),
        ("50", "Lưu chuyển tiền thuần trong kỳ", None, "548.813", "(267.837)"),
        ("60", "Tiền và tương đương tiền đầu kỳ", None, "9.315.440", "8.279.156"),
    ]
    table = _table(rows, extra=glued)
    by_code = {r.code: r for r in table.rows}
    assert "61" in by_code
    assert by_code["61"].label.endswith("ngoại tệ")


def test_footer_page_number_is_not_a_row() -> None:
    rows: list[Row] = [
        ("110", "I. Tiền và các khoản tương đương tiền", None, "3.000", "2.000"),
        ("111", "1. Tiền", None, "1.000", "900.000"),
        ("112", "2. Các khoản tương đương tiền", None, "2.000", "1.100"),
    ]
    footer = [box(290, 296, 800, "3")]
    table = _table(rows, extra=footer)
    assert [r.code for r in table.rows] == ["110", "111", "112"]


def test_one_header_box_over_two_columns_is_split() -> None:
    page = statement_page(
        4,
        title="BÁO CÁO KẾT QUẢ HOẠT ĐỘNG KINH DOANH",
        subtitle="Cho năm tài chính kết thúc ngày 31 tháng 12 năm 2025",
        headers=("", ""),
        rows=[
            ("01", "1. Doanh thu bán hàng", None, "2.000", "1.500"),
            ("02", "2. Các khoản giảm trừ doanh thu", None, "(20)", "(10)"),
            ("10", "3. Doanh thu thuần", None, "1.980", "1.490"),
        ],
    )
    header = box(VALUE_RIGHT[0] - 50, VALUE_RIGHT[1] - 5, 125, "Năm nay Năm trước")
    table = extract_page_table(make_page(4, [*page.boxes, header]))
    assert table is not None
    assert "Năm nay" in table.columns[0].own
    assert "Năm trước" in table.columns[1].own


def test_bank_layout_without_codes_values_on_last_label_line() -> None:
    title = "BÁO CÁO KẾT QUẢ HOẠT ĐỘNG HỢP NHẤT"
    y = 165.0
    boxes = [
        box(170, 330, 80, title),
        box(200, 360, 94, "Cho năm tài chính kết thúc ngày 31 tháng 12 năm 2025"),
        box(318, 348, 125, "Thuyết minh"),
        amount_box("2025", VALUE_RIGHT[0] - 8, 125),
        amount_box("2024", VALUE_RIGHT[1] - 8, 125),
        amount_box("Triệu đồng", VALUE_RIGHT[0], 137),
        amount_box("Triệu đồng", VALUE_RIGHT[1], 137),
        text_box(60, y, "1. Thu nhập lãi và các khoản"),
        text_box(60, y + 11, "thu nhập tương tự"),
        amount_box("108.579.304", VALUE_RIGHT[0], y + 11),
        amount_box("76.505.698", VALUE_RIGHT[1], y + 11),
        text_box(60, y + 25, "2. Chi phí lãi và các chi phí tương tự"),
        amount_box("(51.400.505)", VALUE_RIGHT[0], y + 25),
        amount_box("(34.001.113)", VALUE_RIGHT[1], y + 25),
        text_box(60, y + 39, "I. Thu nhập lãi thuần"),
        amount_box("57.178.799", VALUE_RIGHT[0], y + 39),
        amount_box("42.504.585", VALUE_RIGHT[1], y + 39),
    ]
    table = extract_page_table(make_page(10, boxes), expect_codes=False)
    assert table is not None
    assert not table.has_code_column
    assert table.unit is not None
    assert table.unit.multiplier == 1_000_000
    labels = [r.label for r in table.rows]
    assert labels == [
        "1. Thu nhập lãi và các khoản thu nhập tương tự",
        "2. Chi phí lãi và các chi phí tương tự",
        "I. Thu nhập lãi thuần",
    ]
