"""The sidecar's wire contracts with the Rust core and the React UI.

The models live in the ``spinx_contracts`` package (``packages/spinx-contracts``), shared with the
team server; only :mod:`spinx_backend.contracts.settings` stays here because it embeds the
sidecar's own settings models. ``tools/export_schema.py`` turns the models listed below into
``contracts/schema/contracts.schema.json``, from which TypeScript and Rust types are generated.
"""

from __future__ import annotations

from pydantic import BaseModel

from spinx_backend.contracts.settings import EditableSettings, SettingsView
from spinx_contracts.agent import (
    RunCreated,
    RunRequest,
    RunStatus,
    StreamErrorMessage,
    StreamEventMessage,
    TaskEvent,
)
from spinx_contracts.analytics import Metric, MetricSet
from spinx_contracts.common import ErrorBody
from spinx_contracts.documents import (
    DocumentDetail,
    DocumentIngestRequest,
    DocumentListItem,
    DocumentMeta,
)
from spinx_contracts.financials import FinancialFact, FinancialStatement, FinancialsView
from spinx_contracts.market import (
    CompanyProfile,
    ForeignTradingDay,
    MarketStatus,
    PriceBarEOD,
    ValuationSnapshot,
)
from spinx_contracts.portfolio import (
    PerformanceView,
    Portfolio,
    PortfolioInput,
    PortfolioView,
    StatementCommitRequest,
    StatementCommitResult,
    StatementPreview,
    StatementPreviewRequest,
    TickerPosition,
    Transaction,
    TransactionInput,
)
from spinx_contracts.report import Report, ReportSummary
from spinx_contracts.system import (
    BootstrapMessage,
    Handshake,
    Health,
    SecretStatus,
    SidecarStatus,
)
from spinx_contracts.team import (
    ReportShareStatus,
    TeamLoginRequest,
    TeamLoginResult,
    TeamPreferences,
    TeamQueued,
    TeamReportListing,
    TeamStatus,
    TeamSyncResult,
)
from spinx_contracts.watchlist import WatchlistItem

#: Models whose JSON is *consumed* by Python (validation-mode schema: defaults are optional).
INPUT_MODELS: tuple[type[BaseModel], ...] = (
    BootstrapMessage,
    RunRequest,
    DocumentIngestRequest,
    TeamLoginRequest,
    TeamPreferences,
    PortfolioInput,
    TransactionInput,
    StatementPreviewRequest,
    StatementCommitRequest,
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
    Portfolio,
    PortfolioView,
    Transaction,
    StatementPreview,
    StatementCommitResult,
    PerformanceView,
    TickerPosition,
    SettingsView,
    EditableSettings,
    TeamStatus,
    TeamLoginResult,
    TeamSyncResult,
    TeamQueued,
    TeamReportListing,
    ReportShareStatus,
)

__all__ = ["INPUT_MODELS", "OUTPUT_MODELS"]
