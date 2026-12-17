//! Generic, allowlisted access to the sidecar API plus the binary page images.

use std::time::Instant;

use serde_json::{Map, Value};
use tauri::State;
use tauri::ipc::Response;

use crate::api_routes::{HttpMethod, check_route, is_document_id, query_pairs};
use crate::contracts::ErrorCode;
use crate::error::{CommandError, error_body};
use crate::state::AppState;

fn invalid(message: impl Into<String>, detail: Option<String>) -> CommandError {
    CommandError(error_body(
        ErrorCode::ValidationError,
        message,
        detail,
        false,
    ))
}

/// Call one of the routes in [`crate::api_routes`] and return its JSON (`null` for 204).
#[tauri::command]
pub async fn api_request(
    state: State<'_, AppState>,
    method: HttpMethod,
    path: String,
    query: Option<Map<String, Value>>,
    body: Option<Value>,
) -> Result<Value, CommandError> {
    if let Err(err) = check_route(method, &path) {
        tracing::warn!(?method, path = %path, error = %err, "api_request_refused");
        return Err(invalid("Yêu cầu không được phép", Some(err.to_string())));
    }
    let pairs = query_pairs(query.as_ref())
        .map_err(|e| invalid("Tham số không hợp lệ", Some(e.to_string())))?;
    let client = state.sidecar.client()?;
    let started = Instant::now();
    let result = client
        .request_json(method.as_reqwest(), &path, &pairs, body.as_ref())
        .await;
    let elapsed_ms = started.elapsed().as_millis();
    match &result {
        Ok(_) => tracing::debug!(?method, path = %path, elapsed_ms, "api_request"),
        Err(err) => tracing::info!(
            ?method,
            path = %path,
            elapsed_ms,
            status = ?err.http_status(),
            error = %err,
            "api_request_failed"
        ),
    }
    Ok(result?)
}

/// One page of a stored PDF as PNG bytes (`ArrayBuffer` in the webview).
#[tauri::command]
pub async fn document_page(
    state: State<'_, AppState>,
    document_id: String,
    page: u32,
    dpi: Option<u32>,
) -> Result<Response, CommandError> {
    if !is_document_id(&document_id) || !(1..=10_000).contains(&page) {
        return Err(invalid("Tài liệu hoặc số trang không hợp lệ", None));
    }
    let dpi = dpi.unwrap_or(120).clamp(72, 200);
    let client = state.sidecar.client()?;
    let png = client.document_page(&document_id, page, dpi).await?;
    Ok(Response::new(png.to_vec()))
}
