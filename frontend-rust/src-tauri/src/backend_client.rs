//! Typed HTTP client for the sidecar API (`/v1/...`). Only the Rust core holds the token.

use std::time::Duration;

use bytes::Bytes;
use eventsource_stream::{EventStream, Eventsource};
use futures_util::Stream;
use reqwest::{Method, RequestBuilder, Response};
use serde::de::DeserializeOwned;

use crate::contracts::{ErrorBody, ErrorCode, Health, RunCreated, RunRequest, RunStatus};
use crate::error::{BackendError, error_body};
use crate::sidecar::handshake::PROTOCOL_VERSION;
use crate::sidecar::launch::BackendEndpoint;

const PROTOCOL_HEADER: &str = "X-Spinx-Protocol";
const HEALTH_TIMEOUT: Duration = Duration::from_secs(3);
const REQUEST_TIMEOUT: Duration = Duration::from_secs(30);

/// Shared `reqwest` client for loopback traffic: no proxy, short connect timeout and no global
/// timeout (event streams stay open for the length of a run).
pub fn build_http_client() -> Result<reqwest::Client, reqwest::Error> {
    reqwest::Client::builder()
        .no_proxy()
        .connect_timeout(Duration::from_secs(2))
        .pool_idle_timeout(Duration::from_secs(30))
        .build()
}

#[derive(Clone)]
pub struct BackendClient {
    http: reqwest::Client,
    endpoint: BackendEndpoint,
}

impl BackendClient {
    pub fn new(http: reqwest::Client, endpoint: BackendEndpoint) -> Self {
        Self { http, endpoint }
    }

    pub fn endpoint(&self) -> &BackendEndpoint {
        &self.endpoint
    }

    fn request(&self, method: Method, path: &str) -> RequestBuilder {
        self.http
            .request(method, format!("{}{path}", self.endpoint.base_url))
            .bearer_auth(&self.endpoint.token)
            .header(PROTOCOL_HEADER, PROTOCOL_VERSION.to_string())
    }

    pub async fn health(&self) -> Result<Health, BackendError> {
        let response = self
            .request(Method::GET, "/v1/health")
            .timeout(HEALTH_TIMEOUT)
            .send()
            .await?;
        parse_json(response).await
    }

    pub async fn shutdown(&self) -> Result<(), BackendError> {
        let response = self
            .request(Method::POST, "/v1/shutdown")
            .timeout(HEALTH_TIMEOUT)
            .send()
            .await?;
        ensure_success(response).await.map(|_| ())
    }

    pub async fn create_run(&self, request: &RunRequest) -> Result<RunCreated, BackendError> {
        let response = self
            .request(Method::POST, "/v1/runs")
            .timeout(REQUEST_TIMEOUT)
            .json(request)
            .send()
            .await?;
        parse_json(response).await
    }

    pub async fn get_run(&self, task_id: &str) -> Result<RunStatus, BackendError> {
        let response = self
            .request(
                Method::GET,
                &format!("/v1/runs/{}", encode_segment(task_id)),
            )
            .timeout(REQUEST_TIMEOUT)
            .send()
            .await?;
        parse_json(response).await
    }

    pub async fn cancel_run(&self, task_id: &str) -> Result<RunStatus, BackendError> {
        let response = self
            .request(
                Method::POST,
                &format!("/v1/runs/{}/cancel", encode_segment(task_id)),
            )
            .timeout(REQUEST_TIMEOUT)
            .send()
            .await?;
        parse_json(response).await
    }

    /// Open the SSE stream of a run, resuming after `last_event_id` (0 = from the start).
    pub async fn open_run_events(
        &self,
        task_id: &str,
        last_event_id: u64,
    ) -> Result<EventStream<impl Stream<Item = Result<Bytes, reqwest::Error>> + use<>>, BackendError>
    {
        let response = self
            .request(
                Method::GET,
                &format!("/v1/runs/{}/events", encode_segment(task_id)),
            )
            .header("Accept", "text/event-stream")
            .header("Last-Event-ID", last_event_id.to_string())
            .send()
            .await?;
        let response = ensure_success(response).await?;
        Ok(response.bytes_stream().eventsource())
    }
}

/// Task ids are hex UUIDs; anything else is percent-encoded defensively.
fn encode_segment(segment: &str) -> String {
    segment
        .bytes()
        .map(|b| {
            if b.is_ascii_alphanumeric() || b == b'-' || b == b'_' {
                (b as char).to_string()
            } else {
                format!("%{b:02X}")
            }
        })
        .collect()
}

async fn ensure_success(response: Response) -> Result<Response, BackendError> {
    let status = response.status();
    if status.is_success() {
        return Ok(response);
    }
    let code = status.as_u16();
    let body = match response.bytes().await {
        Ok(bytes) => serde_json::from_slice::<ErrorBody>(&bytes).unwrap_or_else(|_| {
            error_body(
                ErrorCode::Internal,
                format!("Backend trả về HTTP {code}"),
                Some(String::from_utf8_lossy(&bytes).chars().take(500).collect()),
                status.is_server_error(),
            )
        }),
        Err(e) => error_body(
            ErrorCode::Internal,
            format!("Backend trả về HTTP {code}"),
            Some(e.to_string()),
            status.is_server_error(),
        ),
    };
    Err(BackendError::Api { status: code, body })
}

async fn parse_json<T: DeserializeOwned>(response: Response) -> Result<T, BackendError> {
    let response = ensure_success(response).await?;
    let bytes = response.bytes().await?;
    serde_json::from_slice(&bytes).map_err(|e| {
        BackendError::InvalidResponse(format!(
            "{e}: {}",
            String::from_utf8_lossy(&bytes)
                .chars()
                .take(300)
                .collect::<String>()
        ))
    })
}

#[cfg(test)]
mod tests {
    use super::encode_segment;

    #[test]
    fn task_ids_pass_through_and_others_are_encoded() {
        assert_eq!(encode_segment("0af3c9_e1-2"), "0af3c9_e1-2");
        assert_eq!(encode_segment("../x y"), "%2E%2E%2Fx%20y");
    }
}
