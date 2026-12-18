"""BCTC ingestion: PDF/Excel reading, OCR, statement extraction, validation."""

#: Version of the extraction pipeline that produced a document's facts (``DocumentMeta.
#: extractor_version``). Bump it whenever reading, classification, table parsing, period
#: resolution, line mapping, scaling or validation can change the facts of an existing file;
#: ``tests/test_extractor_version.py`` fails until the version and its fingerprint are updated.
#: A higher version replaces a lower one when syncing with the team server (ADR 0011).
EXTRACTOR_VERSION = 1
