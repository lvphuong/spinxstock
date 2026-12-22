//! Native file dialogs: documents to ingest, statements to import, and the portfolio CSV export.
//! The webview gets paths the user picked, never file access, and never chooses where Rust writes.
//!
//! Automated end-to-end tests cannot drive a native dialog: with `SPINX_TEST_PICK_FILES` set to a
//! JSON array of paths, the pickers return those paths instead of opening the dialog; with
//! `SPINX_TEST_SAVE_FILE` set to a path, the export writes there without asking.

use std::path::PathBuf;

use tauri::{AppHandle, State};
use tauri_plugin_dialog::DialogExt;
use tokio::sync::oneshot;

use crate::api_routes::is_portfolio_id;
use crate::contracts::ErrorCode;
use crate::error::{CommandError, error_body};
use crate::state::AppState;

pub const ENV_TEST_PICK_FILES: &str = "SPINX_TEST_PICK_FILES";
pub const ENV_TEST_SAVE_FILE: &str = "SPINX_TEST_SAVE_FILE";

const DEFAULT_EXPORT_NAME: &str = "danh-muc.csv";
const MAX_FILE_NAME: usize = 80;

fn test_env(name: &str) -> Option<String> {
    std::env::var(name).ok().filter(|v| !v.trim().is_empty())
}

fn test_pick(raw: &str) -> Result<Vec<String>, CommandError> {
    serde_json::from_str::<Vec<String>>(raw).map_err(|e| {
        CommandError(error_body(
            ErrorCode::ValidationError,
            format!("{ENV_TEST_PICK_FILES} phải là mảng JSON các đường dẫn"),
            Some(e.to_string()),
            false,
        ))
    })
}

fn dialog_closed<E>(_: E) -> CommandError {
    CommandError(error_body(
        ErrorCode::Internal,
        "Hộp thoại chọn file bị đóng bất thường",
        None,
        false,
    ))
}

/// Let the user choose PDF/Excel files; returns absolute paths (empty if cancelled).
#[tauri::command]
pub async fn pick_document_files(app: AppHandle) -> Result<Vec<String>, CommandError> {
    if let Some(raw) = test_env(ENV_TEST_PICK_FILES) {
        tracing::warn!("test_pick_files");
        return test_pick(&raw);
    }
    let (tx, rx) = oneshot::channel();
    app.dialog()
        .file()
        .set_title("Chọn BCTC (PDF hoặc Excel)")
        .add_filter("BCTC", &["pdf", "xlsx", "xlsm"])
        .pick_files(move |files| {
            let _ = tx.send(files);
        });
    let files = rx.await.map_err(dialog_closed)?;
    Ok(files
        .unwrap_or_default()
        .into_iter()
        .filter_map(|f| f.into_path().ok())
        .map(|p| p.display().to_string())
        .collect())
}

/// Let the user choose one statement to import (DNSE Excel export or spinxstock CSV); returns
/// its absolute path, or `None` if cancelled.
#[tauri::command]
pub async fn pick_statement_file(app: AppHandle) -> Result<Option<String>, CommandError> {
    if let Some(raw) = test_env(ENV_TEST_PICK_FILES) {
        tracing::warn!("test_pick_files");
        return Ok(test_pick(&raw)?.into_iter().next());
    }
    let (tx, rx) = oneshot::channel();
    app.dialog()
        .file()
        .set_title("Chọn sao kê (Excel .xlsx của CTCK hoặc CSV của spinxstock)")
        .add_filter("Sao kê", &["xlsx", "csv"])
        .pick_file(move |file| {
            let _ = tx.send(file);
        });
    let file = rx.await.map_err(dialog_closed)?;
    Ok(file
        .and_then(|f| f.into_path().ok())
        .map(|p| p.display().to_string()))
}

/// A file name the webview suggests for the export, reduced to something every OS accepts.
fn safe_file_name(suggested: Option<&str>) -> String {
    let cleaned: String = suggested
        .unwrap_or_default()
        .chars()
        .map(|c| {
            if c.is_alphanumeric() || matches!(c, ' ' | '-' | '_' | '.') {
                c
            } else {
                '-'
            }
        })
        .take(MAX_FILE_NAME)
        .collect();
    let trimmed = cleaned.trim_matches(|c: char| c == '.' || c == ' ' || c == '-');
    if trimmed.is_empty() {
        return DEFAULT_EXPORT_NAME.to_owned();
    }
    if trimmed.to_lowercase().ends_with(".csv") {
        trimmed.to_owned()
    } else {
        format!("{trimmed}.csv")
    }
}

/// Save a portfolio's ledger as CSV where the user chooses in the save dialog. Returns the path
/// written, or `None` if the user cancelled.
#[tauri::command]
pub async fn export_portfolio(
    app: AppHandle,
    state: State<'_, AppState>,
    portfolio_id: String,
    suggested_name: Option<String>,
) -> Result<Option<String>, CommandError> {
    if !is_portfolio_id(&portfolio_id) {
        return Err(CommandError(error_body(
            ErrorCode::ValidationError,
            "Danh mục không hợp lệ",
            None,
            false,
        )));
    }
    let path = if let Some(raw) = test_env(ENV_TEST_SAVE_FILE) {
        tracing::warn!("test_save_file");
        Some(PathBuf::from(raw))
    } else {
        let name = safe_file_name(suggested_name.as_deref());
        let (tx, rx) = oneshot::channel();
        app.dialog()
            .file()
            .set_title("Lưu sổ giao dịch (CSV)")
            .add_filter("CSV", &["csv"])
            .set_file_name(name)
            .save_file(move |file| {
                let _ = tx.send(file);
            });
        rx.await
            .map_err(dialog_closed)?
            .and_then(|f| f.into_path().ok())
    };
    let Some(mut path) = path else {
        return Ok(None);
    };
    if path.extension().is_none() {
        path.set_extension("csv");
    }
    let client = state.sidecar.client()?;
    let csv = client.portfolio_csv(&portfolio_id).await?;
    std::fs::write(&path, &csv).map_err(|e| {
        CommandError(error_body(
            ErrorCode::Internal,
            "Không ghi được file CSV",
            Some(e.kind().to_string()),
            false,
        ))
    })?;
    tracing::info!(bytes = csv.len(), "portfolio_exported");
    Ok(Some(path.display().to_string()))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_pick_reads_a_json_array() {
        assert_eq!(
            test_pick(r#"["D:\\a.pdf","D:\\b.xlsx"]"#).unwrap(),
            vec![r"D:\a.pdf", r"D:\b.xlsx"]
        );
        assert!(test_pick("D:\\a.pdf").is_err());
    }

    #[test]
    fn export_names_are_tamed() {
        assert_eq!(safe_file_name(Some("DNSE dài hạn")), "DNSE dài hạn.csv");
        assert_eq!(safe_file_name(Some("a/b\\c:d*.CSV")), "a-b-c-d-.CSV");
        assert_eq!(safe_file_name(Some("..\\..\\x")), "x.csv");
        assert_eq!(safe_file_name(Some("  ")), DEFAULT_EXPORT_NAME);
        assert_eq!(safe_file_name(None), DEFAULT_EXPORT_NAME);
        assert_eq!(safe_file_name(Some(&"x".repeat(200))).len(), 84);
    }
}
