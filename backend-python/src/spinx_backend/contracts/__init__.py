"""Wire contracts shared with the Rust core and the React UI.

These Pydantic models are the single source of truth: ``tools/export_schema.py`` turns them into
``contracts/schema/contracts.schema.json``, from which TypeScript and Rust types are generated.
"""

from __future__ import annotations

from pydantic import BaseModel

from spinx_backend.contracts.agent import (
    RunCreated,
    RunRequest,
    RunStatus,
    StreamErrorMessage,
    StreamEventMessage,
    TaskEvent,
)
from spinx_backend.contracts.analytics import Metric, MetricSet
from spinx_backend.contracts.common import ErrorBody
from spinx_backend.contracts.documents import (
    DocumentDetail,
    DocumentIngestRequest,
    DocumentListItem,
    DocumentMeta,
)
from spinx_backend.contracts.financials import FinancialFact, FinancialStatement, FinancialsView
from spinx_backend.contracts.market import (
    CompanyProfile,
    ForeignTradingDay,
    MarketStatus,
    PriceBarEOD,
    ValuationSnapshot,
)
from spinx_backend.contracts.report import Report, ReportSummary
from spinx_backend.contracts.settings import EditableSettings, SettingsView
from spinx_backend.contracts.system import (
    BootstrapMessage,
    Handshake,
    Health,
    SecretStatus,
    SidecarStatus,
)
from spinx_backend.contracts.watchlist import WatchlistItem

#: Models whose JSON is *consumed* by Python (validation-mode schema: defaults are optional).
INPUT_MODELS: tuple[type[BaseModel], ...] = (
    BootstrapMessage,
    RunRequest,
    DocumentIngestRequest,
)

#: Models whose JSON is *produced* by Python or Rust (serialization-mode schema).
OUTPUT_MODELS: tuple[type[BaseModel], ...] = (
    ErrorBody,
    Handshake,
    Health,
    SidecarStatus,
    SecretStatus,
    RunCreated,
    RunStatus,
    TaskEvent,
    StreamEventMessage,
    StreamErrorMessage,
    FinancialFact,
    FinancialStatement,
    DocumentMeta,
    DocumentDetail,
    DocumentListItem,
    FinancialsView,
    MarketStatus,
    PriceBarEOD,
    CompanyProfile,
    ValuationSnapshot,
    ForeignTradingDay,
    Metric,
    MetricSet,
    Report,
    ReportSummary,
    WatchlistItem,
    SettingsView,
    EditableSettings,
)

__all__ = ["INPUT_MODELS", "OUTPUT_MODELS"]
