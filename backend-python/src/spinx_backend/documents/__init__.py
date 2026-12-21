"""BCTC ingestion: PDF/Excel reading, OCR, statement extraction, validation."""

# The version lives in the shared contracts: the team server checks uploads against it.
from spinx_contracts.documents import EXTRACTOR_VERSION

__all__ = ["EXTRACTOR_VERSION"]
