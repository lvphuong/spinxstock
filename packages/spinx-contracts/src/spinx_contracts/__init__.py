"""spinxstock wire contracts: the single source of truth for data crossing a process boundary.

Pure Pydantic models with no dependency on the sidecar, so the desktop sidecar
(``spinx_backend``) and the team server (``spinx_server``) share them without pulling in PDF/OCR
libraries. ``spinx_backend.contracts`` lists the models exported to JSON Schema for the Rust core
and the React UI (``tools/export_schema.py``).
"""
