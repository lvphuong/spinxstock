//! Wire types generated at compile time from `contracts/schema/contracts.schema.json`.
//!
//! The Pydantic models in `packages/spinx-contracts/src/spinx_contracts/` are the single source of
//! truth. Regenerate the schema with `scripts/gen-contracts.ps1`; never edit these types by hand.
#![allow(clippy::all, clippy::pedantic, missing_docs, dead_code)]

typify::import_types!(schema = "../../contracts/schema/contracts.schema.json");
