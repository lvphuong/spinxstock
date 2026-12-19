//! Team server sign-in and sign-out (ADR 0011).
//!
//! The password goes from the webview through here to the sidecar, which signs in and returns the
//! device token. The token is stored here (Credential Manager) and never handed to the webview:
//! it gets a `TeamStatus`. The sidecar routes used here are not on the webview's route list.

use reqwest::Method;
use serde_json::{Value, json};
use tauri::State;

use crate::backend_client::BackendClient;
use crate::contracts::{ErrorCode, TeamLoginResult, TeamStatus};
use crate::error::{CommandError, error_body};
use crate::secrets;
use crate::state::AppState;

const LOGIN_PATH: &str = "/v1/team/login";
const LOGOUT_PATH: &str = "/v1/team/logout";

fn unreadable(err: &serde_json::Error) -> CommandError {
    CommandError(error_body(
        ErrorCode::Internal,
        "Backend trả dữ liệu đăng nhập không đọc được",
        Some(err.to_string()),
        false,
    ))
}

async fn sidecar_logout(client: &BackendClient) -> Result<Value, CommandError> {
    Ok(client
        .request_json(Method::POST, LOGOUT_PATH, &[], None)
        .await?)
}

/// Sign in to a team server. Returns the session as the webview may see it.
#[tauri::command]
pub async fn team_login(
    state: State<'_, AppState>,
    server_url: String,
    username: String,
    password: String,
) -> Result<TeamStatus, CommandError> {
    let client = state.sidecar.client()?;
    let body = json!({"server_url": server_url, "username": username, "password": password});
    drop(password);
    let reply = client
        .request_json(Method::POST, LOGIN_PATH, &[], Some(&body))
        .await;
    drop(body);
    let result: TeamLoginResult = serde_json::from_value(reply?).map_err(|e| unreadable(&e))?;
    if let Err(err) = secrets::store_team_token(&result.token) {
        // Not kept here, the session would end at the next restart while the token stayed valid
        // on the server: revoke it now.
        tracing::warn!(error = %err, "team_token_store_failed");
        if let Err(revoke) = sidecar_logout(&client).await {
            tracing::warn!(error = ?revoke.0.message, "team_token_revoke_failed");
        }
        return Err(CommandError(error_body(
            ErrorCode::Internal,
            "Không lưu được phiên đăng nhập vào Windows Credential Manager",
            Some(err.to_string()),
            false,
        )));
    }
    tracing::info!("team_signed_in");
    Ok(result.status)
}

/// Sign out: the sidecar revokes the token on the server (when it answers) and stops using it;
/// the stored token is removed in any case.
#[tauri::command]
pub async fn team_logout(state: State<'_, AppState>) -> Result<TeamStatus, CommandError> {
    let outcome = match state.sidecar.client() {
        Ok(client) => sidecar_logout(&client).await,
        Err(err) => Err(err.into()),
    };
    if let Err(err) = secrets::remove_team_token() {
        tracing::warn!(error = %err, "team_token_remove_failed");
    }
    tracing::info!(ok = outcome.is_ok(), "team_signed_out");
    serde_json::from_value(outcome?).map_err(|e| unreadable(&e))
}
