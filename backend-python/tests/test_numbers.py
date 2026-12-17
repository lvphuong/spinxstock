from decimal import Decimal

import pytest

from spinx_backend.documents.numbers import (
    NumberStyle,
    UnitScale,
    detect_number_style,
    detect_unit,
    looks_like_amount,
    parse_amount,
    scale_to_vnd,
)
from spinx_backend.documents.text import fold, legacy_font_ratio, vietnamese_mark_ratio


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("45.976.740.865.120", "45976740865120"),
        ("(36.094.499.132)", "-36094499132"),
        ("-36.094.499.132", "-36094499132"),
        ("1.174", "1174"),  # EPS in VND
        ("5", "5"),
        ("12,5", "12.5"),
        ("1.234,56", "1234.56"),
        ("1.737 .312.610.072", "1737312610072"),  # OCR inserted a space
        (" 280.491.632.591 ", "280491632591"),
    ],
)
def test_parse_vn_amounts(raw: str, expected: str) -> None:
    parsed = parse_amount(raw)
    assert parsed is not None
    assert parsed.value == Decimal(expected)


def test_dash_is_nil_zero() -> None:
    for dash in ("-", "–", "—"):
        parsed = parse_amount(dash)
        assert parsed is not None
        assert parsed.value == 0
        assert parsed.is_nil


@pytest.mark.parametrize(
    "raw",
    ["", "35s.416.764.330", "3r3", "5 L5 13.185.419", "1.23.456", "12.34", "(-5)", "VI.12", "abc"],
)
def test_rejects_malformed(raw: str) -> None:
    assert parse_amount(raw) is None


def test_unbalanced_parenthesis_is_negative_but_flagged() -> None:
    parsed = parse_amount("(36.094.499.132")
    assert parsed is not None
    assert parsed.value == Decimal(-36094499132)
    assert parsed.repaired


def test_english_style() -> None:
    parsed = parse_amount("(1,234,567.5)", NumberStyle.EN)
    assert parsed is not None
    assert parsed.value == Decimal("-1234567.5")
    assert parse_amount("1.234.567", NumberStyle.EN) is None


def test_detect_number_style() -> None:
    assert detect_number_style(["1.234.567", "(2.000)", "5"]) is NumberStyle.VN
    assert detect_number_style(["1,234,567", "2,000,000", "1.234.567"]) is NumberStyle.EN
    assert detect_number_style([]) is NumberStyle.VN


def test_looks_like_amount_excludes_codes_and_notes() -> None:
    assert looks_like_amount("7.377.342.139.505")
    assert looks_like_amount("(346.643.599.150)")
    assert looks_like_amount("-")
    assert not looks_like_amount("110")
    assert not looks_like_amount("5")
    assert not looks_like_amount("VI.12")


@pytest.mark.parametrize(
    ("line", "multiplier"),
    [
        ("Đơn vị: VND", 1),
        ("Don vi: VND", 1),
        ("Đơn vị tính: triệu đồng", 1_000_000),
        ("ĐVT: Triệu VND", 1_000_000),
        ("Đơn vị tính: tỷ đồng", 1_000_000_000),
        ("Đơn vị: nghìn đồng", 1_000),
        ("Đơn vị tính: Đồng", 1),
    ],
)
def test_detect_unit(line: str, multiplier: int) -> None:
    unit = detect_unit(line)
    assert unit is not None
    assert unit.multiplier == multiplier


def test_detect_unit_ignores_company_names() -> None:
    assert detect_unit("CÔNG TY CỔ PHẦN FPT") is None
    assert detect_unit("Tổng công ty") is None


def test_scale_to_vnd() -> None:
    parsed = parse_amount("(1.234,5)")
    assert parsed is not None
    assert scale_to_vnd(parsed, UnitScale(Decimal(1_000_000), "triệu đồng")) == Decimal(
        -1_234_500_000
    )


def test_fold_handles_ocr_noise() -> None:
    assert fold("Tổng cộng TÀI SẢN (270=100+200)") == "tong cong tai san 270 100 200"
    assert fold("Đơn vị tính: VNĐ") == "don vi tinh vnd"


def test_text_quality_ratios() -> None:
    assert vietnamese_mark_ratio("Báo cáo tình hình tài chính hợp nhất") > 0.25
    assert vietnamese_mark_ratio("sAo cAo riNH HiNu rAI cHiNH Hgp NnAr") < 0.05
    assert legacy_font_ratio("B¸o c¸o tµi chÝnh") > 0.1
    assert legacy_font_ratio("Báo cáo tài chính") == 0


def test_table_amount_repairs_are_flagged() -> None:
    from spinx_backend.documents.numbers import parse_table_amount

    comma = parse_table_amount("3.837.081.314,767")
    assert comma is not None
    assert comma.value == Decimal(3_837_081_314_767)
    assert comma.repaired
    trailing = parse_table_amount("4.233.698.718.701.")
    assert trailing is not None
    assert trailing.value == Decimal(4_233_698_718_701)
    assert trailing.repaired
    middle = parse_table_amount("12.115.004,334.447")
    assert middle is not None
    assert middle.value == Decimal(12_115_004_334_447)
    assert middle.repaired
    stray = parse_table_amount("(24.615.031.864.1.40)")
    assert stray is not None
    assert stray.value == Decimal(-24_615_031_864_140)
    assert stray.repaired
    assert parse_table_amount("9.8531542:739.370") is None
    clean = parse_table_amount("(95.220.287.214)")
    assert clean is not None
    assert not clean.repaired
    assert parse_table_amount("12,5") is not None  # a real decimal stays a decimal


def test_strong_amounts() -> None:
    from spinx_backend.documents.numbers import is_strong_amount

    assert is_strong_amount("45.976.740.865.120")
    assert is_strong_amount("(36.094.499.132)")
    assert is_strong_amount("5.216")
    assert is_strong_amount("-")
    assert is_strong_amount("3.837.081.314,767")
    assert not is_strong_amount("2025")
    assert not is_strong_amount("110")
    assert not is_strong_amount("26")
    assert not is_strong_amount("5(a)")


def test_unit_detection_tolerates_ocr() -> None:
    from spinx_backend.documents.numbers import detect_unit, detect_unit_words

    hpg = detect_unit("Don vj: VND")
    assert hpg is not None
    assert hpg.multiplier == 1
    for header in ("triçu dông", "triu dông", "triệu đồng"):
        unit = detect_unit_words(header)
        assert unit is not None, header
        assert unit.multiplier == 1_000_000
    assert detect_unit_words("31/12/2025") is None
    assert detect_unit_words("Thuyết minh") is None
    vnd = detect_unit_words("2025 VND")
    assert vnd is not None
    assert vnd.multiplier == 1
