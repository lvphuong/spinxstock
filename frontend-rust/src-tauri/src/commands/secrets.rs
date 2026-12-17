//! API keys for the settings screen. Values go in, only `SecretStatus` flags come out.

use crate::contracts::{ErrorCode, SecretAccount, SecretStatus};
use crate::error::{CommandError, error_body};
use crate::secrets::{self, SecretError};

fn to_command_error(err: &SecretError) -> CommandError {
    let (code, message) = match err {
        SecretError::Store(_) => (
            ErrorCode::Internal,
            "Không ghi được vào Windows Credential Manager",
        ),
        SecretError::Disabled => (
            ErrorCode::Internal,
            "Credential Manager đang tắt trong phiên này",
        ),
        _ => (ErrorCode::ValidationError, "API key không hợp lệ"),
    };
    CommandError(error_body(code, message, Some(err.to_string()), false))
}

#[tauri::command]
pub fn secret_status() -> Vec<SecretStatus> {
    secrets::status()
}

/// Store a key. It reaches the sidecar at its next start (see `sidecar_restart`).
#[tauri::command]
pub fn set_secret(
    account: SecretAccount,
    value: String,
) -> Result<Vec<SecretStatus>, CommandError> {
    secrets::store(account, &value).map_err(|e| to_command_error(&e))?;
    Ok(secrets::status())
}

#[tauri::command]
pub fn delete_secret(account: SecretAccount) -> Result<Vec<SecretStatus>, CommandError> {
    secrets::remove(account).map_err(|e| to_command_error(&e))?;
    Ok(secrets::status())
}
