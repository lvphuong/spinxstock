use serde_json::Value;
use tauri::State;
use tauri::ipc::Channel;

use crate::api_routes::is_task_id;
use crate::contracts::{ErrorCode, RunRequest, RunStatus};
use crate::error::{CommandError, error_body};
use crate::sse::{ReconnectPolicy, relay_run_events};
use crate::state::AppState;

/// Start a run and stream its events to `on_event` (`UiStreamMessage` JSON objects).
/// Returns the task id as soon as the backend accepts the run.
#[tauri::command]
pub async fn start_run(
    state: State<'_, AppState>,
    request: RunRequest,
    on_event: Channel<Value>,
) -> Result<String, CommandError> {
    let client = state.sidecar.client()?;
    let created = client.create_run(&request).await?;
    let task_id = created.task_id;
    tracing::info!(task_id = %task_id, kind = ?request.kind, "command_start_run");
    tauri::async_runtime::spawn(relay_run_events(
        client,
        task_id.clone(),
        on_event,
        ReconnectPolicy::default(),
    ));
    Ok(task_id)
}

/// Stream the events of a task started elsewhere (an ingest or index job created through
/// `api_request`). Events are replayed from the start, so none are missed.
#[tauri::command]
pub async fn follow_run(
    state: State<'_, AppState>,
    task_id: String,
    on_event: Channel<Value>,
) -> Result<(), CommandError> {
    if !is_task_id(&task_id) {
        return Err(CommandError(error_body(
            ErrorCode::ValidationError,
            "Mã tác vụ không hợp lệ",
            None,
            false,
        )));
    }
    let client = state.sidecar.client()?;
    tracing::info!(task_id = %task_id, "command_follow_run");
    tauri::async_runtime::spawn(relay_run_events(
        client,
        task_id,
        on_event,
        ReconnectPolicy::default(),
    ));
    Ok(())
}

#[tauri::command]
pub async fn cancel_run(
    state: State<'_, AppState>,
    task_id: String,
) -> Result<RunStatus, CommandError> {
    tracing::info!(task_id = %task_id, "command_cancel_run");
    let client = state.sidecar.client()?;
    Ok(client.cancel_run(&task_id).await?)
}
