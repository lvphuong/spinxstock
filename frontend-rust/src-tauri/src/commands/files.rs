//! Native file picker for documents to ingest (the webview gets paths, never file access).
//!
//! Automated end-to-end tests cannot drive a native dialog: with `SPINX_TEST_PICK_FILES` set to a
//! JSON array of paths, the command returns those paths instead of opening the dialog.

use tauri::AppHandle;
use tauri_plugin_dialog::DialogExt;
use tokio::sync::oneshot;

use crate::contracts::ErrorCode;
use crate::error::{CommandError, error_body};

pub const ENV_TEST_PICK_FILES: &str = "SPINX_TEST_PICK_FILES";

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

/// Let the user choose PDF/Excel files; returns absolute paths (empty if cancelled).
#[tauri::command]
pub async fn pick_document_files(app: AppHandle) -> Result<Vec<String>, CommandError> {
    if let Some(raw) = std::env::var(ENV_TEST_PICK_FILES)
        .ok()
        .filter(|v| !v.trim().is_empty())
    {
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
    let files = rx.await.map_err(|_| {
        CommandError(error_body(
            ErrorCode::Internal,
            "Hộp thoại chọn file bị đóng bất thường",
            None,
            false,
        ))
    })?;
    Ok(files
        .unwrap_or_default()
        .into_iter()
        .filter_map(|f| f.into_path().ok())
        .map(|p| p.display().to_string())
        .collect())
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
}
