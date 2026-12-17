"""Verify extracted numbers with accounting identities.

A value is never corrected. Each identity that holds marks its participants *verified*; values
that only take part in failing identities are marked *conflict*, and when exactly one participant
of a failing identity is unconfirmed, the value implied by the identity is reported next to it so
a person can check the page. Values in no identity stay *unverified*.

Conventions:

* missing lines count as 0 (statements omit empty lines);
* ``|x|`` marks expense lines whose sign varies by company. If such a line is printed negative,
  both readings are tried: "expense shown in parentheses" and "a genuinely negative expense"
  (a reversal), and the identity holds if either does;
* several rules for the same target are alternatives (e.g. total equity with or without
  non-controlling interests): the target passes if one of them holds, and the others are not
  held against anyone;
* tolerance is one printed unit per two terms, for rounding in "triệu đồng" statements.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from itertools import product

from spinx_backend.contracts.common import VerificationStatus
from spinx_backend.documents.taxonomy import Rule, Term

MAX_FLEX_TERMS = 6


@dataclass(frozen=True, slots=True)
class RuleCheck:
    rule: Rule
    ok: bool
    target_value: Decimal
    computed: Decimal  # best (closest) evaluation of the right-hand side
    present: tuple[str, ...]  # right-hand keys with a value
    missing: tuple[str, ...]
    term_values: tuple[tuple[str, Decimal], ...] = ()  # printed values of the present terms

    @property
    def diff(self) -> Decimal:
        return self.target_value - self.computed

    @property
    def participants(self) -> tuple[str, ...]:
        return (self.rule.target, *self.present)


def _tolerance(unit: Decimal, terms: int) -> Decimal:
    return unit * max(1, (terms + 2) // 2)


def _evaluate(
    rule: Rule, terms: list[Term], values: Mapping[str, Decimal], unit: Decimal
) -> RuleCheck:
    fixed = Decimal(0)
    flex: list[tuple[int, Decimal]] = []
    for term in terms:
        value = values[term.code]
        if term.absolute and value < 0 and len(flex) < MAX_FLEX_TERMS:
            flex.append((term.sign, value))
        elif term.absolute:
            fixed += term.sign * abs(value)
        else:
            fixed += term.sign * value
    target = values[rule.target]
    best: Decimal | None = None
    for choice in product((False, True), repeat=len(flex)):
        total = fixed + sum(
            (
                sign * (value if keep_sign else abs(value))
                for (sign, value), keep_sign in zip(flex, choice, strict=True)
            ),
            Decimal(0),
        )
        if best is None or abs(target - total) < abs(target - best):
            best = total
    assert best is not None
    referenced = {t.code for t in terms}
    return RuleCheck(
        rule,
        ok=abs(target - best) <= _tolerance(unit, len(terms)),
        target_value=target,
        computed=best,
        present=tuple(t.code for t in terms),
        missing=tuple(t.code for t in rule.terms if t.code not in referenced),
        term_values=tuple((t.code, values[t.code]) for t in terms),
    )


def check_rules(values: Mapping[str, Decimal], rules: list[Rule], unit: Decimal) -> list[RuleCheck]:
    """Evaluate every rule whose target and at least one term are present.

    Companies sometimes add their own sub-codes ("26b": cash of a subsidiary deconsolidated).
    A suffixed code that no rule knows is tried as an extra term next to its base code; that
    variant is used only when it makes the identity hold."""
    known = {r.target for r in rules} | {t.code for r in rules for t in r.terms}
    unknown = [k for k in values if k not in known and re.fullmatch(r"\d{2,3}[a-z]", k)]
    checks: list[RuleCheck] = []
    for rule in rules:
        if rule.target not in values:
            continue
        present = [t for t in rule.terms if t.code in values]
        if not present:
            continue
        check = _evaluate(rule, present, values, unit)
        extras = [
            Term(t.sign, k, t.absolute) for t in rule.terms for k in unknown if k[:-1] == t.code
        ]
        if not check.ok and extras:
            extended = _evaluate(rule, present + extras, values, unit)
            if extended.ok:
                check = extended
        checks.append(check)
    return checks


def derive_unreadable(
    values: Mapping[str, Decimal], rules: list[Rule], unreadable: set[str], trusted: set[str]
) -> dict[str, str]:
    """For a printed but unreadable cell, the value an identity gives from trusted lines (read
    and not in conflict). Only reported as a note: it never replaces the printed figure."""
    notes: dict[str, str] = {}
    for rule in rules:
        if rule.target not in unreadable or rule.target in notes:
            continue
        if not rule.terms or not all(t.code in values and t.code in trusted for t in rule.terms):
            continue
        total = sum(
            (t.sign * (abs(values[t.code]) if t.absolute else values[t.code]) for t in rule.terms),
            Decimal(0),
        )
        notes[rule.target] = (
            f"Theo đẳng thức {rule.text}, giá trị tính được là {_fmt(total)} "
            "(chỉ để tham khảo, không thay cho số in trên báo cáo)."
        )
    return notes


@dataclass(slots=True)
class KeyVerdict:
    status: VerificationStatus
    notes: list[str] = field(default_factory=list)


def _fmt(value: Decimal) -> str:
    text = f"{abs(value):,.0f}".replace(",", ".")
    return f"({text})" if value < 0 else text


def resolve(
    checks: list[RuleCheck],
    keys: set[str],
    *,
    describe: Mapping[str, str] | None = None,
    extra_verified: Mapping[str, list[str]] | None = None,
) -> dict[str, KeyVerdict]:
    """Status per key from rule outcomes. ``extra_verified`` adds confirmations from outside the
    statement (cross-statement checks), key -> notes."""
    name = describe or {}
    passed_targets = {c.rule.target for c in checks if c.ok}
    relevant_failures = [c for c in checks if not c.ok and c.rule.target not in passed_targets]
    verified_by: dict[str, list[str]] = defaultdict(list)
    for check in checks:
        if check.ok:
            for key in check.participants:
                verified_by[key].append(check.rule.text)
    for key, notes in (extra_verified or {}).items():
        verified_by[key].extend(notes)

    verdicts = {key: KeyVerdict(VerificationStatus.UNVERIFIED) for key in keys}
    for key in keys:
        if verified_by.get(key):
            verdicts[key] = KeyVerdict(
                VerificationStatus.VERIFIED, [f"Khớp đẳng thức: {r}" for r in verified_by[key][:3]]
            )
    for check in relevant_failures:
        doubtful = [k for k in check.participants if k in keys and not verified_by.get(k)]
        message = (
            f"Không khớp đẳng thức {check.rule.text}: vế trái {_fmt(check.target_value)}, "
            f"vế phải {_fmt(check.computed)} (chênh {_fmt(check.diff)})."
        )
        implied: dict[str, Decimal] = {}
        if len(doubtful) == 1:
            key = doubtful[0]
            if key == check.rule.target:
                implied[key] = check.computed
            else:
                term = next(t for t in check.rule.terms if t.code == key)
                value = dict(check.term_values)[key]
                if not term.absolute or value >= 0:
                    # target = rest + sign * value  =>  value' = value + sign * diff
                    implied[key] = value + term.sign * check.diff
        for key in doubtful:
            verdict = verdicts[key]
            verdict.status = VerificationStatus.CONFLICT
            note = message
            if key in implied:
                note += (
                    f" Giá trị suy ra từ đẳng thức cho {name.get(key, key)}: {_fmt(implied[key])}."
                )
            if 0 < len(check.missing) <= 3:
                note += f" Cũng có thể do không đọc được dòng {', '.join(check.missing)}."
            verdict.notes.append(note)
    return verdicts
