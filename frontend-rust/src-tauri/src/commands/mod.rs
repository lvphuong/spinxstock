//! Tauri commands exposed to the webview (`invoke(...)`).
//!
//! The webview never talks to the Python sidecar directly: every call goes through these commands,
//! so the bearer token stays inside the Rust process.

pub mod api;
pub mod files;
pub mod runs;
pub mod secrets;
pub mod system;
pub mod team;
