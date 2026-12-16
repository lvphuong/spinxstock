use tauri::State;

use crate::contracts::SidecarStatus;
use crate::error::CommandError;
use crate::state::AppState;

/// Name of the event that carries every `SidecarStatus` change to the webview.
pub const SIDECAR_STATUS_EVENT: &str = "sidecar://status";

#[tauri::command]
pub fn sidecar_status(state: State<'_, AppState>) -> SidecarStatus {
    state.sidecar.status()
}

#[tauri::command]
pub async fn sidecar_restart(state: State<'_, AppState>) -> Result<SidecarStatus, CommandError> {
    tracing::info!("command_sidecar_restart");
    Ok(state.sidecar.restart().await?)
}
