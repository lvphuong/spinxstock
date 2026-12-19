//! Integration test against the real Python sidecar (spawned through `uv run`).
//!
//! Run with: `cargo test --features sidecar-it --test sidecar_it -- --test-threads=1`
//!
//! `SPINX_BACKEND_CMD` (JSON array) is honoured, so the same tests run against the PyInstaller
//! build: `SPINX_BACKEND_CMD='["…/backend-python/dist/spinx-backend/spinx-backend.exe"]'`.

#![cfg(feature = "sidecar-it")]

use std::sync::Arc;
use std::time::Duration;

use serde_json::{Value, json};
use spinxstock_lib::contracts::{ProviderSecrets, RunRequest, SidecarState};
use spinxstock_lib::sidecar::launch::{self, LaunchMode};
use spinxstock_lib::sidecar::{SidecarHandle, SupervisorConfig};
use spinxstock_lib::sse::{ReconnectPolicy, relay_run_events};

const READY_TIMEOUT: Duration = Duration::from_secs(120);

fn spawn_sidecar(data_dir: &std::path::Path) -> SidecarHandle {
    // Only the command override: an attach URL in the developer's shell must not leak in.
    let launch = launch::resolve(
        |key| {
            (key == launch::ENV_BACKEND_CMD)
                .then(|| std::env::var(key).ok())
                .flatten()
        },
        None,
    )
    .expect("launch mode");
    assert!(
        matches!(launch, LaunchMode::Spawn(_)),
        "debug build spawns a sidecar"
    );
    let mut config = SupervisorConfig::new(
        launch,
        data_dir.to_path_buf(),
        ProviderSecrets {
            anthropic_api_key: None,
            embedding_api_key: None,
            dnse_api_key: None,
            dnse_api_secret: None,
            team_server_token: None,
        },
    );
    config.health_interval = Duration::from_millis(500);
    SidecarHandle::spawn(config, Arc::new(|_| {})).expect("spawn supervisor")
}

async fn wait_ready(
    handle: &SidecarHandle,
    min_restarts: u64,
) -> spinxstock_lib::contracts::SidecarStatus {
    handle
        .wait_for(
            |s| s.state == SidecarState::Ready && s.restarts >= min_restarts,
            READY_TIMEOUT,
        )
        .await
        .unwrap_or_else(|| panic!("sidecar not ready: {:?}", handle.status()))
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn demo_run_streams_and_shutdown_leaves_no_process() {
    let dir = tempfile::tempdir().unwrap();
    let handle = spawn_sidecar(dir.path());
    let status = wait_ready(&handle, 0).await;
    let pid = u32::try_from(status.pid.expect("pid")).unwrap();

    let client = handle.client().expect("client");
    let health = client.health().await.expect("health");
    assert_eq!(health.protocol, 1);

    let request: RunRequest =
        serde_json::from_value(json!({"kind": "demo", "question": "Thử IPC", "ticker": "FPT"}))
            .unwrap();
    let created = client.create_run(&request).await.expect("create run");

    let (tx, mut rx) = tokio::sync::mpsc::unbounded_channel::<Value>();
    let last_seq = relay_run_events(
        client,
        created.task_id.clone(),
        tx,
        ReconnectPolicy::default(),
    )
    .await
    .expect("relay");

    let mut messages = Vec::new();
    while let Ok(message) = rx.try_recv() {
        messages.push(message);
    }
    assert!(
        messages.iter().all(|m| m["kind"] == "event"),
        "{messages:?}"
    );
    let types: Vec<&str> = messages
        .iter()
        .map(|m| m["event"]["payload"]["type"].as_str().unwrap())
        .collect();
    assert_eq!(types.first(), Some(&"run.started"));
    assert_eq!(types.last(), Some(&"run.completed"));
    assert!(types.contains(&"tool.call") && types.contains(&"tool.result"));
    let seqs: Vec<u64> = messages
        .iter()
        .map(|m| m["event"]["seq"].as_u64().unwrap())
        .collect();
    assert_eq!(seqs, (1..=last_seq).collect::<Vec<_>>());

    handle.shutdown().await;
    assert_eq!(handle.status().state, SidecarState::Stopped);
    assert!(handle.client().is_err());
    #[cfg(windows)]
    {
        tokio::time::sleep(Duration::from_millis(300)).await;
        assert!(
            !spinxstock_lib::sidecar::job_object::process_alive(pid),
            "python process {pid} survived shutdown"
        );
    }
    let _ = pid;
}

#[cfg(windows)]
#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn killed_backend_is_restarted() {
    let dir = tempfile::tempdir().unwrap();
    let handle = spawn_sidecar(dir.path());
    let first = wait_ready(&handle, 0).await;
    let first_pid = first.pid.unwrap();

    // Kill only the python process (not uv): the supervisor must notice and restart.
    let status = std::process::Command::new("taskkill")
        .args(["/PID", &first_pid.to_string(), "/F"])
        .output()
        .expect("taskkill");
    assert!(status.status.success(), "{status:?}");

    let second = wait_ready(&handle, 1).await;
    assert_ne!(second.pid, Some(first_pid));
    assert_eq!(second.restarts, 1);
    assert!(handle.client().unwrap().health().await.is_ok());

    handle.shutdown().await;
    tokio::time::sleep(Duration::from_millis(300)).await;
    let second_pid = u32::try_from(second.pid.unwrap()).unwrap();
    assert!(!spinxstock_lib::sidecar::job_object::process_alive(
        second_pid
    ));
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn manual_restart_resets_and_recovers() {
    let dir = tempfile::tempdir().unwrap();
    let handle = spawn_sidecar(dir.path());
    let first = wait_ready(&handle, 0).await;

    handle.restart().await.expect("restart");
    let second = handle
        .wait_for(
            |s| s.state == SidecarState::Ready && s.pid != first.pid,
            READY_TIMEOUT,
        )
        .await
        .expect("ready after manual restart");
    assert_eq!(second.restarts, 0, "manual restarts are not failures");

    handle.shutdown().await;
}
