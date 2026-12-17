from __future__ import annotations

from spinx_backend.contracts.financials import AccountingRegime, StatementType
from spinx_backend.documents.mapping import label_score, map_rows, strip_enumerator
from spinx_backend.documents.statements import StatementRow


def _row(label: str, code: str | None = None, indent: float = 60) -> StatementRow:
    return StatementRow(
        page_number=1,
        code=code,
        label_lines=[label],
        note=None,
        cells=[],
        y=0,
        bbox=(indent, 0, 300, 8),
        indent=indent,
    )


def test_strip_enumerator() -> None:
    assert strip_enumerator("01 thu nhap lai") == "thu nhap lai"
    assert strip_enumerator("iii luu chuyen tien") == "luu chuyen tien"
    assert strip_enumerator("a nguyen gia") == "nguyen gia"


def test_label_score_tolerates_ocr_noise_and_truncation() -> None:
    assert label_score("thu nhap lai thuan", "thu nhap lai thuan") == 1.0
    assert label_score("thu nhp li thuan", "thu nhap lai thuan") > 0.75
    assert (
        label_score(
            "cac khoan tien gui va cho vay cac to chuc",
            "cac khoan tien gui va cho vay cac to chuc tin dung khac",
        )
        > 0.75
    )
    assert label_score("chi phi hoat dong", "thu nhap lai thuan") < 0.6


def test_enterprise_rows_map_by_printed_code() -> None:
    rows = [_row("Tiền", "111"), _row("Mã lạ của công ty", "159")]
    mapped = map_rows(
        rows, AccountingRegime.TT200_2014, StatementType.BALANCE_SHEET, has_codes=True
    )
    assert mapped[0].key == "111"
    assert mapped[0].mapped
    assert mapped[1].canonical == "BS.UNMAPPED.C159"
    assert not mapped[1].mapped


def test_bank_rows_align_to_the_template_in_order() -> None:
    rows = [
        _row("1. Thu nhập lãi và các khoản thu nhập tương tự"),
        _row("2. Chi phí lãi và các chi phí tương tự"),
        _row("I. Thu nhp li thuần"),  # OCR noise
        _row("3. Thu nhập từ hoạt động dịch vụ"),
        _row("4. Chi phí hoạt động dịch vụ"),
        _row("II. Lãi thuần từ hoạt động dịch vụ"),
        _row("Dòng giải thích không có trong mẫu"),
        _row("VIII. Chi phí hoạt động"),
    ]
    mapped = map_rows(
        rows, AccountingRegime.BANK_SBV, StatementType.INCOME_STATEMENT, has_codes=False
    )
    keys = [m.key for m in mapped]
    assert keys[:6] == [
        "INTEREST_INCOME",
        "INTEREST_EXPENSE",
        "NET_INTEREST_INCOME",
        "FEE_INCOME",
        "FEE_EXPENSE",
        "NET_FEE_INCOME",
    ]
    assert not mapped[6].mapped
    assert mapped[6].canonical.startswith("IS.UNMAPPED.")
    assert keys[7] == "OPERATING_EXPENSES"
