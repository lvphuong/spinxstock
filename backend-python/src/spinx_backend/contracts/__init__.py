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
from spinx_backend.contracts.common import ErrorBody
from spinx_backend.contracts.documents import DocumentMeta
from spinx_backend.contracts.financials import FinancialFact, FinancialStatement
from spinx_backend.contracts.market import CompanyProfile, PriceBarEOD, ValuationSnapshot
from spinx_backend.contracts.report import Report
from spinx_backend.contracts.system import BootstrapMessage, Handshake, Health, SidecarStatus

#: Models whose JSON is *consumed* by Python (validation-mode schema: defaults are optional).
INPUT_MODELS: tuple[type[BaseModel], ...] = (
    BootstrapMessage,
    RunRequest,
)

#: Models whose JSON is *produced* by Python or Rust (serialization-mode schema).
OUTPUT_MODELS: tuple[type[BaseModel], ...] = (
    ErrorBody,
    Handshake,
    Health,
    SidecarStatus,
    RunCreated,
    RunStatus,
    TaskEvent,
    StreamEventMessage,
    StreamErrorMessage,
    FinancialFact,
    FinancialStatement,
    DocumentMeta,
    PriceBarEOD,
    CompanyProfile,
    ValuationSnapshot,
    Report,
)

__all__ = ["INPUT_MODELS", "OUTPUT_MODELS"]
