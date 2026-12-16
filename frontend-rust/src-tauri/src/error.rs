//! Error types of the Rust core and their mapping to the shared `ErrorBody` contract.

use std::time::Duration;

use serde::Serialize;

use crate::contracts::{ErrorBody, ErrorCode};

/// Failures while starting or supervising the Python sidecar process.
#[derive(Debug, thiserror::Error)]
pub enum SidecarError {
    #[error("không khởi động được tiến trình backend: {0}")]
    Spawn(#[source] std::io::Error),
    #[error("backend không báo sẵn sàng sau {0:?}")]
    HandshakeTimeout(Duration),
    #[error("backend đã thoát trước khi sẵn sàng (mã thoát {code:?}). stderr: {stderr_tail}")]
    ExitedEarly {
        code: Option<i32>,
        stderr_tail: String,
    },
    #[error("dòng handshake không hợp lệ: {0}")]
    InvalidHandshake(String),
    #[error("phiên bản giao thức không khớp: app={expected}, backend={actual}")]
    ProtocolMismatch { expected: i64, actual: i64 },
    #[error("cấu hình khởi chạy backend không hợp lệ: {0}")]
    Launch(String),
    #[error("lỗi Job Object của Windows: {0}")]
    JobObject(String),
    #[error("lỗi I/O với tiến trình backend: {0}")]
    Io(#[from] std::io::Error),
    #[error("không tạo được bootstrap: {0}")]
    Bootstrap(#[from] serde_json::Error),
    #[error("supervisor của backend đã dừng")]
    SupervisorGone,
}

/// Failures while talking to a running sidecar over HTTP.
#[derive(Debug, thiserror::Error)]
pub enum BackendError {
    #[error("backend chưa sẵn sàng")]
    NotReady,
    #[error("không kết nối được backend: {0}")]
    Transport(#[from] reqwest::Error),
    #[error("{} (HTTP {status})", .body.message)]
    Api { status: u16, body: ErrorBody },
    #[error("phản hồi không hợp lệ từ backend: {0}")]
    InvalidResponse(String),
}

impl BackendError {
    pub fn http_status(&self) -> Option<u16> {
        match self {
            Self::Api { status, .. } => Some(*status),
            _ => None,
        }
    }
}

pub fn error_body(
    code: ErrorCode,
    message: impl Into<String>,
    detail: Option<String>,
    retryable: bool,
) -> ErrorBody {
    ErrorBody {
        code,
        message: message.into(),
        detail,
        retryable,
    }
}

impl From<&BackendError> for ErrorBody {
    fn from(err: &BackendError) -> Self {
        match err {
            BackendError::NotReady => error_body(
                ErrorCode::BackendUnavailable,
                "Backend đang khởi động hoặc không chạy",
                None,
                true,
            ),
            BackendError::Transport(e) => error_body(
                ErrorCode::BackendUnavailable,
                "Không kết nối được backend",
                Some(e.to_string()),
                true,
            ),
            BackendError::Api { body, .. } => body.clone(),
            BackendError::InvalidResponse(detail) => error_body(
                ErrorCode::Internal,
                "Phản hồi không hợp lệ từ backend",
                Some(detail.clone()),
                false,
            ),
        }
    }
}

impl From<&SidecarError> for ErrorBody {
    fn from(err: &SidecarError) -> Self {
        error_body(
            ErrorCode::BackendUnavailable,
            "Không khởi động được backend",
            Some(err.to_string()),
            true,
        )
    }
}

/// Error returned by Tauri commands; reaches the webview as an `ErrorBody` JSON object.
#[derive(Debug, Serialize)]
#[serde(transparent)]
pub struct CommandError(pub ErrorBody);

impl From<BackendError> for CommandError {
    fn from(err: BackendError) -> Self {
        Self(ErrorBody::from(&err))
    }
}

impl From<SidecarError> for CommandError {
    fn from(err: SidecarError) -> Self {
        Self(ErrorBody::from(&err))
    }
}
