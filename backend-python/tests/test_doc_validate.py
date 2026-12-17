from __future__ import annotations

from decimal import Decimal

from spinx_backend.contracts.common import VerificationStatus
from spinx_backend.contracts.financials import AccountingRegime, StatementType
from spinx_backend.documents.taxonomy import Term, parse_rule, rules_for, unmapped_canonical
from spinx_backend.documents.validate import check_rules, derive_unreadable, resolve

D = Decimal


def test_parse_rule() -> None:
    rule = parse_rule("60 = 50 - |51| - 52")
    assert rule.target == "60"
    assert rule.terms == (Term(1, "50", False), Term(-1, "51", True), Term(-1, "52", False))


def test_sum_rule_passes_within_rounding_tolerance() -> None:
    rules = [parse_rule("110 = 111 + 112")]
    (check,) = check_rules({"110": D(600), "111": D(400), "112": D(201)}, rules, D(1))
    assert check.ok  # one printed unit per two terms
    (check,) = check_rules({"110": D(600), "111": D(400), "112": D(210)}, rules, D(1))
    assert not check.ok
    assert check.diff == D(-10)


def test_absolute_terms_accept_either_sign_convention() -> None:
    rules = [parse_rule("20 = 10 - |11|")]
    printed_negative = {"20": D(580), "10": D(1980), "11": D(-1400)}
    printed_positive = {"20": D(580), "10": D(1980), "11": D(1400)}
    assert check_rules(printed_negative, rules, D(1))[0].ok
    assert check_rules(printed_positive, rules, D(1))[0].ok


def test_missing_lines_count_as_zero_and_rules_need_a_target() -> None:
    rules = [parse_rule("130 = 131 + 135 + 137")]
    (check,) = check_rules({"130": D(400), "131": D(450), "137": D(-50)}, rules, D(1))
    assert check.ok
    assert check.missing == ("135",)
    assert check_rules({"131": D(450)}, rules, D(1)) == []


def test_company_sub_code_is_tried_next_to_its_base_code() -> None:
    rules = [parse_rule("30 = 21 + 26")]
    values = {"30": D(100), "21": D(70), "26": D(20), "26b": D(10)}
    (check,) = check_rules(values, rules, D(1))
    assert check.ok


def test_resolve_conflict_with_implied_value_for_the_single_doubtful_line() -> None:
    rules = [parse_rule("110 = 111 + 112"), parse_rule("100 = 110 + 130")]
    values = {"100": D(1000), "110": D(600), "111": D(400), "112": D(210), "130": D(400)}
    checks = check_rules(values, rules, D(1))
    verdicts = resolve(checks, set(values), describe={"112": "Tương đương tiền"})
    assert verdicts["100"].status is VerificationStatus.VERIFIED
    assert verdicts["110"].status is VerificationStatus.VERIFIED  # confirmed by rule 100
    assert verdicts["112"].status is VerificationStatus.CONFLICT
    assert verdicts["111"].status is VerificationStatus.CONFLICT
    notes = " ".join(verdicts["112"].notes)
    assert "Không khớp đẳng thức 110 = 111 + 112" in notes


def test_resolve_alternative_rules_for_the_same_target() -> None:
    rules = [parse_rule("60 = 50 - |51| - 52"), parse_rule("60 = 61 + 62")]
    values = {"60": D(200), "50": D(250), "51": D(50), "52": D(0), "61": D(150), "62": D(10)}
    checks = check_rules(values, rules, D(1))
    verdicts = resolve(checks, set(values))
    assert verdicts["60"].status is VerificationStatus.VERIFIED
    assert all(v.status is not VerificationStatus.CONFLICT for v in verdicts.values())


def test_derive_unreadable_reports_but_never_fills() -> None:
    rules = [parse_rule("70 = 50 + 60 + 61")]
    values = {"50": D(548), "60": D(9315), "61": D(-10)}
    notes = derive_unreadable(values, rules, {"70"}, set(values))
    assert "9.853" in notes["70"]
    assert "không thay cho số in" in notes["70"]
    assert derive_unreadable(values, rules, {"70"}, {"50"}) == {}  # untrusted inputs


def test_rules_exist_for_every_supported_regime() -> None:
    for regime in (AccountingRegime.TT200_2014, AccountingRegime.TT99_2025):
        assert rules_for(regime, StatementType.BALANCE_SHEET)
        assert rules_for(regime, StatementType.INCOME_STATEMENT)
    assert rules_for(AccountingRegime.TT200_2014, StatementType.CASH_FLOW, "direct")
    assert unmapped_canonical(StatementType.BALANCE_SHEET, "159", "") == "BS.UNMAPPED.C159"
