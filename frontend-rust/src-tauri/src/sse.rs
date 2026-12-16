//! Relays a run's SSE stream from the sidecar to the webview.
//!
//! Rust checks only the envelope (`task_id`, `seq`, `payload.type`) and forwards the event JSON
//! unchanged, wrapped as `{"kind":"event","event":…}` (`StreamEventMessage`). If the stream breaks,
//! it reconnects with `Last-Event-ID` and drops duplicates; if it cannot resume, it sends a single
//! `{"kind":"stream_error",…}` (`StreamErrorMessage`).

use std::time::Duration;

use futures_util::StreamExt;
use serde_json::{Value, json};

use crate::backend_client::BackendClient;
use crate::contracts::{ErrorBody, ErrorCode};
use crate::error::{BackendError, error_body};

/// Event types after which the backend closes the stream.
pub const TERMINAL_EVENT_TYPES: [&str; 3] = ["run.completed", "run.failed", "run.cancelled"];

pub fn is_terminal(event_type: &str) -> bool {
    TERMINAL_EVENT_TYPES.contains(&event_type)
}

/// Where relayed messages go: a Tauri `Channel` in the app, an mpsc channel in tests.
pub trait EventSink: Send + Sync + 'static {
    fn send(&self, message: Value) -> Result<(), String>;
}

impl EventSink for tauri::ipc::Channel<Value> {
    fn send(&self, message: Value) -> Result<(), String> {
        tauri::ipc::Channel::send(self, message).map_err(|e| e.to_string())
    }
}

impl EventSink for tokio::sync::mpsc::UnboundedSender<Value> {
    fn send(&self, message: Value) -> Result<(), String> {
        tokio::sync::mpsc::UnboundedSender::send(self, message).map_err(|e| e.to_string())
    }
}

#[derive(Debug, Clone, PartialEq)]
pub struct Envelope {
    pub seq: u64,
    pub event_type: String,
    pub event: Value,
}

#[derive(Debug, thiserror::Error, PartialEq, Eq)]
pub enum EnvelopeError {
    #[error("event không phải JSON hợp lệ: {0}")]
    Json(String),
    #[error("event thiếu hoặc sai trường `{0}`")]
    Field(&'static str),
    #[error("event thuộc task khác: chờ {expected}, nhận {actual}")]
    WrongTask { expected: String, actual: String },
}

/// Validate the envelope of one SSE `data:` payload (a `TaskEvent`).
pub fn validate_envelope(data: &str, expected_task: &str) -> Result<Envelope, EnvelopeError> {
    let event: Value =
        serde_json::from_str(data).map_err(|e| EnvelopeError::Json(e.to_string()))?;
    let task_id = event
        .get("task_id")
        .and_then(Value::as_str)
        .ok_or(EnvelopeError::Field("task_id"))?;
    if task_id != expected_task {
        return Err(EnvelopeError::WrongTask {
            expected: expected_task.to_owned(),
            actual: task_id.to_owned(),
        });
    }
    let seq = event
        .get("seq")
        .and_then(Value::as_u64)
        .filter(|s| *s >= 1)
        .ok_or(EnvelopeError::Field("seq"))?;
    let event_type = event
        .get("payload")
        .and_then(|p| p.get("type"))
        .and_then(Value::as_str)
        .filter(|t| !t.is_empty())
        .ok_or(EnvelopeError::Field("payload.type"))?
        .to_owned();
    Ok(Envelope {
        seq,
        event_type,
        event,
    })
}

#[derive(Debug, Clone, Copy)]
pub struct ReconnectPolicy {
    pub max_attempts: u32,
    pub delay: Duration,
}

impl Default for ReconnectPolicy {
    fn default() -> Self {
        Self {
            max_attempts: 5,
            delay: Duration::from_millis(500),
        }
    }
}

#[derive(Debug, thiserror::Error)]
pub enum RelayError {
    #[error("{0}")]
    Envelope(#[from] EnvelopeError),
    #[error("không gửi được tới giao diện: {0}")]
    Sink(String),
    #[error("mất luồng event: {0}")]
    Interrupted(String),
    #[error("{0}")]
    Backend(#[from] BackendError),
}

fn event_message(event: Value) -> Value {
    json!({ "kind": "event", "event": event })
}

fn error_message(error: &ErrorBody) -> Value {
    json!({ "kind": "stream_error", "error": error })
}

/// Relay one run until its terminal event, reconnecting on transient failures.
pub async fn relay_run_events(
    client: BackendClient,
    task_id: String,
    sink: impl EventSink,
    policy: ReconnectPolicy,
) -> Result<u64, RelayError> {
    let result = relay_inner(&client, &task_id, &sink, policy).await;
    if let Err(err) = &result {
        tracing::warn!(task_id = %task_id, error = %err, "relay_failed");
        let body = match err {
            RelayError::Backend(e) => ErrorBody::from(e),
            RelayError::Envelope(e) => error_body(
                ErrorCode::Internal,
                "Event từ backend không đúng hợp đồng dữ liệu",
                Some(e.to_string()),
                false,
            ),
            RelayError::Interrupted(detail) => error_body(
                ErrorCode::StreamInterrupted,
                "Mất kết nối luồng tiến trình của tác vụ",
                Some(detail.clone()),
                true,
            ),
            RelayError::Sink(_) => return result, // the webview is gone; nobody to tell
        };
        let _ = sink.send(error_message(&body));
    }
    result
}

async fn relay_inner(
    client: &BackendClient,
    task_id: &str,
    sink: &impl EventSink,
    policy: ReconnectPolicy,
) -> Result<u64, RelayError> {
    let mut last_seq: u64 = 0;
    let mut failures: u32 = 0;
    loop {
        let reason = match client.open_run_events(task_id, last_seq).await {
            Ok(mut stream) => {
                let mut reason = "luồng đóng trước event kết thúc".to_owned();
                while let Some(item) = stream.next().await {
                    let event = match item {
                        Ok(event) => event,
                        Err(e) => {
                            reason = e.to_string();
                            break;
                        }
                    };
                    if event.data.trim().is_empty() {
                        continue;
                    }
                    let envelope = validate_envelope(&event.data, task_id)?;
                    if envelope.seq <= last_seq {
                        continue; // replayed after a reconnect
                    }
                    last_seq = envelope.seq;
                    failures = 0;
                    sink.send(event_message(envelope.event))
                        .map_err(RelayError::Sink)?;
                    if is_terminal(&envelope.event_type) {
                        return Ok(last_seq);
                    }
                }
                reason
            }
            // The task does not exist (any more): retrying cannot help.
            Err(err) if err.http_status() == Some(404) => return Err(err.into()),
            Err(err) => err.to_string(),
        };
        failures += 1;
        tracing::debug!(task_id, last_seq, failures, reason = %reason, "relay_reconnect");
        if failures > policy.max_attempts {
            return Err(RelayError::Interrupted(reason));
        }
        tokio::time::sleep(policy.delay).await;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const TASK: &str = "abc123";

    fn data(seq: u64, kind: &str) -> String {
        json!({
            "task_id": TASK,
            "seq": seq,
            "ts": "2026-12-16T00:00:00Z",
            "payload": {"type": kind}
        })
        .to_string()
    }

    #[test]
    fn valid_envelope() {
        let env = validate_envelope(&data(3, "tool.call"), TASK).unwrap();
        assert_eq!(env.seq, 3);
        assert_eq!(env.event_type, "tool.call");
        assert_eq!(env.event["task_id"], TASK);
    }

    #[test]
    fn rejects_bad_envelopes() {
        assert!(matches!(
            validate_envelope("{", TASK),
            Err(EnvelopeError::Json(_))
        ));
        assert_eq!(
            validate_envelope(&data(0, "x"), TASK),
            Err(EnvelopeError::Field("seq"))
        );
        assert_eq!(
            validate_envelope(&data(1, ""), TASK),
            Err(EnvelopeError::Field("payload.type"))
        );
        assert!(matches!(
            validate_envelope(&data(1, "x"), "other"),
            Err(EnvelopeError::WrongTask { .. })
        ));
        assert_eq!(
            validate_envelope(r#"{"seq":1,"payload":{"type":"x"}}"#, TASK),
            Err(EnvelopeError::Field("task_id"))
        );
    }

    #[test]
    fn terminal_types() {
        assert!(is_terminal("run.completed"));
        assert!(is_terminal("run.failed"));
        assert!(is_terminal("run.cancelled"));
        assert!(!is_terminal("tool.result"));
    }

    #[test]
    fn messages_have_ui_shape() {
        let msg = event_message(json!({"seq": 1}));
        assert_eq!(msg["kind"], "event");
        let body = error_body(ErrorCode::StreamInterrupted, "x", None, true);
        let err = error_message(&body);
        assert_eq!(err["kind"], "stream_error");
        assert_eq!(err["error"]["code"], "STREAM_INTERRUPTED");
    }
}
