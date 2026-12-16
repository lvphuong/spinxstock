use serde_json::Value;
use tauri::State;
use tauri::ipc::Channel;

use crate::contracts::{RunRequest, RunStatus};
use crate::error::CommandError;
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

#[tauri::command]
pub async fn cancel_run(
    state: State<'_, AppState>,
    task_id: String,
) -> Result<RunStatus, CommandError> {
    tracing::info!(task_id = %task_id, "command_cancel_run");
    let client = state.sidecar.client()?;
    Ok(client.cancel_run(&task_id).await?)
}
