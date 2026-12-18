from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from pydantic import TypeAdapter, ValidationError

from spinx_backend.tools import export_schema
from spinx_contracts.agent import StepOutcome, TaskEvent, ToolResultPayload
from spinx_contracts.common import (
    ApiSource,
    DocumentSource,
    Period,
    PeriodType,
    SourceRef,
    VerificationStatus,
)
from spinx_contracts.financials import (
    AccountingRegime,
    FinancialFact,
    LineItem,
    ReportScope,
    StatementType,
    Unit,
)
from spinx_contracts.report import Report

DOC_ID = "a" * 64


def _fact(**overrides: object) -> FinancialFact:
    data: dict[str, object] = {
        "id": "f1",
        "ticker": "VCB",
        "period": "2025FY",
        "statement_type": StatementType.BALANCE_SHEET,
        "scope": ReportScope.CONSOLIDATED,
        "regime": AccountingRegime.BANK_SBV,
        "line_item": LineItem(canonical_code="BS.TOTAL_ASSETS", label_vi="Tổng tài sản"),
        "value": "2087654321000000.5",
        "unit": Unit.VND,
        "status": VerificationStatus.VERIFIED,
        "sources": [
            DocumentSource(document_id=DOC_ID, file_name="VCB_BCTC_2025.pdf", page=12),
        ],
    }
    data.update(overrides)
    return FinancialFact.model_validate(data)


class TestDecimalStr:
    def test_large_value_round_trips_exactly_as_string(self) -> None:
        fact = _fact()
        payload = json.loads(fact.model_dump_json())
        assert payload["value"] == "2087654321000000.5"
        assert FinancialFact.model_validate(payload).value == Decimal("2087654321000000.5")

    def test_int_is_accepted(self) -> None:
        assert _fact(value=1_000).value == Decimal(1000)

    def test_float_is_rejected(self) -> None:
        with pytest.raises(ValidationError, match="float"):
            _fact(value=1.5)

    def test_exponent_notation_is_rejected(self) -> None:
        with pytest.raises(ValidationError):
            _fact(value="1e9")

    def test_serialises_without_exponent(self) -> None:
        fact = _fact(value=Decimal("1E+12"))
        assert json.loads(fact.model_dump_json())["value"] == "1000000000000"


class TestFinancialFactRules:
    def test_missing_requires_null_value(self) -> None:
        with pytest.raises(ValidationError, match="missing"):
            _fact(status=VerificationStatus.MISSING)

    def test_null_value_requires_missing_status(self) -> None:
        with pytest.raises(ValidationError, match="missing"):
            _fact(value=None)

    def test_missing_fact_is_valid_without_sources(self) -> None:
        fact = _fact(value=None, status=VerificationStatus.MISSING, sources=[])
        assert fact.value is None

    def test_value_without_source_is_rejected(self) -> None:
        with pytest.raises(ValidationError, match="nguồn"):
            _fact(sources=[])

    def test_unknown_field_is_rejected(self) -> None:
        with pytest.raises(ValidationError):
            _fact(guess="1000")


class TestSourceRef:
    adapter: TypeAdapter[SourceRef] = TypeAdapter(SourceRef)

    def test_discriminated_by_kind(self) -> None:
        src = self.adapter.validate_python(
            {
                "kind": "api",
                "provider": "vnstock",
                "dataset": "income_statement",
                "upstream": "KBS",
                "fetched_at": "2026-12-16T02:00:00Z",
                "params": {"ticker": "FPT", "period": "quarter"},
            }
        )
        assert isinstance(src, ApiSource)
        assert src.fetched_at == datetime(2026, 12, 16, 2, tzinfo=UTC)

    def test_page_must_be_positive(self) -> None:
        with pytest.raises(ValidationError):
            self.adapter.validate_python(
                {"kind": "document", "document_id": DOC_ID, "file_name": "x.pdf", "page": 0}
            )

    def test_tool_result_event_round_trip(self) -> None:
        event = TaskEvent(
            task_id="t1",
            seq=3,
            ts=datetime(2026, 12, 16, tzinfo=UTC),
            payload=ToolResultPayload(
                step_id="s",
                call_id="c",
                tool_name="get_income_statement",
                outcome=StepOutcome.OK,
                duration_ms=12,
                summary="ok",
                sources=[DocumentSource(document_id=DOC_ID, file_name="a.pdf", page=3)],
            ),
        )
        restored = TaskEvent.model_validate_json(event.model_dump_json())
        assert restored == event


class TestPeriod:
    @pytest.mark.parametrize(
        ("text", "kind", "index"),
        [
            ("2025Q3", PeriodType.QUARTER, 3),
            ("2025H1", PeriodType.HALF, 1),
            ("20259M", PeriodType.NINE_MONTHS, None),
            ("2025FY", PeriodType.FULL_YEAR, None),
        ],
    )
    def test_parse_and_format(self, text: str, kind: PeriodType, index: int | None) -> None:
        period = Period.parse(text)
        assert (period.period_type, period.index) == (kind, index)
        assert period.id == text

    @pytest.mark.parametrize("text", ["2025Q5", "2025H3", "25Q1", "2025"])
    def test_rejects_invalid(self, text: str) -> None:
        with pytest.raises(ValueError, match="không hợp lệ"):
            Period.parse(text)


def test_generated_schema_is_up_to_date() -> None:
    """contracts/schema must match the Pydantic models (run scripts/gen-contracts.ps1)."""
    assert export_schema.main(["--check"]) == 0


def test_schema_defines_every_event_payload() -> None:
    definitions = export_schema.build_contract_schema()["definitions"]
    mapping = definitions["TaskEvent"]["properties"]["payload"]["discriminator"]["mapping"]
    assert set(mapping) >= {"run.started", "tool.call", "tool.result", "run.completed"}
    # Output schemas list defaulted fields as required (non-optional in generated types).
    assert "kind" in definitions["DocumentSource"]["required"]


def test_report_saved_before_run_metadata_still_loads() -> None:
    """Reports stored by earlier builds lack the run metadata and citation details."""
    old = {
        "id": "rpt_0123456789abcdef",
        "ticker": "ABC",
        "title": "ABC: Sức khỏe tài chính?",
        "created_at": "2026-12-17T08:00:00Z",
        "provider": "anthropic",
        "model": "claude-opus-5-5",
        "facts": {"markdown": "- Tổng tài sản [^c1]"},
        "analysis": {"markdown": ""},
        "risks_disclaimer": {"markdown": ""},
        "citations": [
            {
                "id": "c1",
                "source": {"kind": "document", "document_id": "ab" * 32, "file_name": "x.pdf",
                           "page": 3},
            }
        ],
        "grounding": {"checked_numbers": 1, "unmatched": [], "passed": True},
    }  # fmt: skip
    report = Report.model_validate(old)
    assert report.question is None
    assert report.answered_models == []
    assert report.author is None
    assert report.citations[0].quantities == []
    assert report.citations[0].label is None


def test_period_end_order_is_chronological() -> None:
    order = ["2025Q1", "2025H1", "2025Q2", "20259M", "2025Q3", "2025FY", "2025H2", "2025Q4"]
    keys = [Period.parse(p).end_order for p in order]
    assert keys == sorted(keys)
    assert Period.parse("2025H1").end_order == Period.parse("2025Q2").end_order
    assert Period.parse("2025FY").end_order == Period.parse("2025Q4").end_order
    assert Period.parse("2024FY").end_order < Period.parse("2025Q1").end_order
