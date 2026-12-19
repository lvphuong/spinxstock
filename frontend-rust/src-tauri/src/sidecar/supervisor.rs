//! Supervises the Python sidecar: spawn, handshake, health checks, restart with backoff, shutdown.
//!
//! A single actor task owns the child process. The rest of the app talks to it through a cloneable
//! [`SidecarHandle`]: status is published on a `watch` channel (and pushed to the webview through
//! the [`StatusListener`]), while restart/shutdown requests travel over an `mpsc` channel.
//!
//! State machine (`SidecarState`):
//! `starting → ready ⇄ degraded`, any running state `→ restarting → starting`,
//! too many restarts in the window `→ failed` (manual restart only), app exit `→ stopped`.

use std::collections::VecDeque;
use std::path::PathBuf;
use std::process::Stdio;
use std::sync::{Arc, Mutex, PoisonError};
use std::time::{Duration, Instant};

use serde_json::json;
use tokio::io::{AsyncBufReadExt, AsyncRead, AsyncWriteExt, BufReader};
use tokio::process::{Child, ChildStdin, ChildStdout, Command};
use tokio::sync::{mpsc, oneshot, watch};
use tokio::time::MissedTickBehavior;

use super::handshake::{PROTOCOL_VERSION, handshake_port, parse_ready_line};
#[cfg(windows)]
use super::job_object::JobObject;
use super::launch::{BackendEndpoint, LaunchCommand, LaunchMode};
use crate::backend_client::{BackendClient, build_http_client};
use crate::contracts::{
    BootstrapMessage, Handshake, LogLevel, ProviderSecrets, SidecarMode, SidecarState,
    SidecarStatus,
};
use crate::error::{BackendError, SidecarError};

/// Called on every status change (the app emits it to the webview as `sidecar://status`).
pub type StatusListener = Arc<dyn Fn(&SidecarStatus) + Send + Sync>;

/// Reads the provider API keys again before each spawn, so a key saved on the settings screen
/// reaches the next backend process (keys travel only in the bootstrap message).
#[derive(Clone)]
pub struct SecretsLoader(pub Arc<dyn Fn() -> ProviderSecrets + Send + Sync>);

impl std::fmt::Debug for SecretsLoader {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("SecretsLoader(..)")
    }
}

const STDERR_TAIL_LINES: usize = 40;
#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

// ------------------------------------------------------------------------------------------
// Restart policy
// ------------------------------------------------------------------------------------------

#[derive(Debug, Clone, Copy)]
pub struct RestartPolicy {
    pub base_delay: Duration,
    pub max_delay: Duration,
    pub window: Duration,
    pub max_restarts_in_window: usize,
}

impl Default for RestartPolicy {
    fn default() -> Self {
        Self {
            base_delay: Duration::from_secs(1),
            max_delay: Duration::from_secs(30),
            window: Duration::from_secs(5 * 60),
            max_restarts_in_window: 5,
        }
    }
}

/// Exponential backoff (1, 2, 4 … capped) with a budget of restarts per sliding window.
#[derive(Debug)]
pub struct RestartTracker {
    policy: RestartPolicy,
    history: VecDeque<Instant>,
}

impl RestartTracker {
    pub fn new(policy: RestartPolicy) -> Self {
        Self {
            policy,
            history: VecDeque::new(),
        }
    }

    /// Record a restart at `now`. Returns the delay to wait first, or `None` when the budget for
    /// the window is exhausted (the supervisor then gives up and reports `failed`).
    pub fn next_delay(&mut self, now: Instant) -> Option<Duration> {
        while let Some(&oldest) = self.history.front() {
            if now.saturating_duration_since(oldest) > self.policy.window {
                self.history.pop_front();
            } else {
                break;
            }
        }
        if self.history.len() >= self.policy.max_restarts_in_window {
            return None;
        }
        self.history.push_back(now);
        let exponent = u32::try_from(self.history.len() - 1)
            .unwrap_or(u32::MAX)
            .min(16);
        let delay = self.policy.base_delay.saturating_mul(1_u32 << exponent);
        Some(delay.min(self.policy.max_delay))
    }

    pub fn reset(&mut self) {
        self.history.clear();
    }
}

/// Allowed transitions of the sidecar state machine (same-state updates are always allowed).
pub fn is_valid_transition(from: SidecarState, to: SidecarState) -> bool {
    use SidecarState::{Degraded, Failed, Ready, Restarting, Starting, Stopped};
    from == to
        || matches!(
            (from, to),
            (Starting, Ready | Degraded | Restarting | Failed | Stopped)
                | (Ready, Degraded | Restarting | Stopped)
                | (Degraded, Ready | Restarting | Failed | Stopped)
                | (Restarting, Starting | Ready | Degraded | Failed | Stopped)
                | (Failed, Restarting | Starting | Stopped)
        )
}

// ------------------------------------------------------------------------------------------
// Configuration
// ------------------------------------------------------------------------------------------

#[derive(Debug, Clone)]
pub struct SupervisorConfig {
    pub launch: LaunchMode,
    pub data_dir: PathBuf,
    pub config_path: Option<PathBuf>,
    pub log_level: LogLevel,
    pub secrets: ProviderSecrets,
    /// When set, replaces `secrets` before every spawn.
    pub secrets_loader: Option<SecretsLoader>,
    pub handshake_timeout: Duration,
    pub health_interval: Duration,
    pub failures_before_restart: u32,
    pub shutdown_grace: Duration,
    pub restart: RestartPolicy,
}

impl SupervisorConfig {
    pub fn new(launch: LaunchMode, data_dir: PathBuf, secrets: ProviderSecrets) -> Self {
        let config_path = Some(data_dir.join("config").join("settings.toml"));
        Self {
            launch,
            data_dir,
            config_path,
            log_level: LogLevel::Info,
            secrets,
            secrets_loader: None,
            // `uv run` may need to sync the environment on a first dev launch.
            handshake_timeout: if cfg!(debug_assertions) {
                Duration::from_secs(120)
            } else {
                Duration::from_secs(30)
            },
            health_interval: Duration::from_secs(5),
            failures_before_restart: 3,
            shutdown_grace: Duration::from_secs(3),
            restart: RestartPolicy::default(),
        }
    }
}

// ------------------------------------------------------------------------------------------
// Handle (used by Tauri commands)
// ------------------------------------------------------------------------------------------

enum Request {
    Restart(oneshot::Sender<()>),
    Shutdown(oneshot::Sender<()>),
}

#[derive(Clone)]
pub struct SidecarHandle {
    requests: mpsc::Sender<Request>,
    status: watch::Receiver<SidecarStatus>,
    endpoint: watch::Receiver<Option<BackendEndpoint>>,
    http: reqwest::Client,
}

impl SidecarHandle {
    /// Start the supervisor actor. Returns immediately; progress is reported through status.
    pub fn spawn(config: SupervisorConfig, listener: StatusListener) -> Result<Self, SidecarError> {
        let http = build_http_client()
            .map_err(|e| SidecarError::Launch(format!("không tạo được HTTP client: {e}")))?;
        let mode = match config.launch {
            LaunchMode::Spawn(_) => SidecarMode::Spawned,
            LaunchMode::Attach(_) => SidecarMode::Attached,
        };
        let initial = SidecarStatus {
            state: SidecarState::Starting,
            mode,
            pid: None,
            port: None,
            version: None,
            restarts: 0,
            last_error: None,
        };
        let (status_tx, status_rx) = watch::channel(initial.clone());
        let (endpoint_tx, endpoint_rx) = watch::channel(None);
        let (request_tx, request_rx) = mpsc::channel(8);
        listener(&initial);

        let tracker = RestartTracker::new(config.restart);
        let actor = Supervisor {
            config,
            http: http.clone(),
            status: status_tx,
            endpoint: endpoint_tx,
            listener,
            process: None,
            client: None,
            tracker,
        };
        tauri::async_runtime::spawn(actor.run(request_rx));
        Ok(Self {
            requests: request_tx,
            status: status_rx,
            endpoint: endpoint_rx,
            http,
        })
    }

    pub fn status(&self) -> SidecarStatus {
        self.status.borrow().clone()
    }

    /// A client for the running backend, or `NotReady` while starting/restarting/failed.
    pub fn client(&self) -> Result<BackendClient, BackendError> {
        let state = self.status.borrow().state;
        if !matches!(state, SidecarState::Ready | SidecarState::Degraded) {
            return Err(BackendError::NotReady);
        }
        let endpoint = self
            .endpoint
            .borrow()
            .clone()
            .ok_or(BackendError::NotReady)?;
        Ok(BackendClient::new(self.http.clone(), endpoint))
    }

    /// Stop the current backend (if any) and start a fresh one, resetting the restart budget.
    pub async fn restart(&self) -> Result<SidecarStatus, SidecarError> {
        let (ack, done) = oneshot::channel();
        self.requests
            .send(Request::Restart(ack))
            .await
            .map_err(|_| SidecarError::SupervisorGone)?;
        done.await.map_err(|_| SidecarError::SupervisorGone)?;
        Ok(self.status())
    }

    /// Gracefully stop the backend and the supervisor. Safe to call more than once.
    pub async fn shutdown(&self) {
        let (ack, done) = oneshot::channel();
        if self.requests.send(Request::Shutdown(ack)).await.is_ok() {
            let _ = done.await;
        }
    }

    /// Wait until the status satisfies `predicate` (used by tests and diagnostics).
    pub async fn wait_for(
        &self,
        mut predicate: impl FnMut(&SidecarStatus) -> bool,
        timeout: Duration,
    ) -> Option<SidecarStatus> {
        let mut rx = self.status.clone();
        match tokio::time::timeout(timeout, rx.wait_for(|s| predicate(s))).await {
            Ok(Ok(status)) => Some(status.clone()),
            _ => None,
        }
    }
}

// ------------------------------------------------------------------------------------------
// Actor
// ------------------------------------------------------------------------------------------

struct ManagedProcess {
    child: Child,
    stdin: Option<ChildStdin>,
    #[cfg(windows)]
    job: Option<JobObject>,
    stderr_tail: Arc<Mutex<VecDeque<String>>>,
}

enum Exit {
    Shutdown(Option<oneshot::Sender<()>>),
    Restart(oneshot::Sender<()>),
    Failure(String),
}

enum Wake {
    Elapsed,
    Request(Request),
    Closed,
}

struct Supervisor {
    config: SupervisorConfig,
    http: reqwest::Client,
    status: watch::Sender<SidecarStatus>,
    endpoint: watch::Sender<Option<BackendEndpoint>>,
    listener: StatusListener,
    process: Option<ManagedProcess>,
    client: Option<BackendClient>,
    tracker: RestartTracker,
}

impl Supervisor {
    async fn run(mut self, mut requests: mpsc::Receiver<Request>) {
        loop {
            let exit = match self.config.launch.clone() {
                LaunchMode::Attach(endpoint) => self.run_attached(endpoint, &mut requests).await,
                LaunchMode::Spawn(command) => match self.start(&command).await {
                    Ok(()) => self.monitor(&mut requests).await,
                    Err(err) => Exit::Failure(err.to_string()),
                },
            };

            match exit {
                Exit::Shutdown(ack) => return self.finish(ack).await,
                Exit::Restart(ack) => {
                    tracing::info!("sidecar_manual_restart");
                    self.tracker.reset();
                    self.stop_process(true).await;
                    self.update(|s| {
                        s.state = SidecarState::Restarting;
                        s.last_error = None;
                    });
                    let _ = ack.send(());
                }
                Exit::Failure(reason) => {
                    tracing::warn!(reason = %reason, "sidecar_failure");
                    self.stop_process(false).await;
                    if let Some(delay) = self.tracker.next_delay(Instant::now()) {
                        self.update(|s| {
                            s.state = SidecarState::Restarting;
                            s.restarts += 1;
                            s.last_error = Some(reason.clone());
                        });
                        match wait_or_request(delay, &mut requests).await {
                            Wake::Elapsed => {}
                            Wake::Request(Request::Restart(ack)) => {
                                self.tracker.reset();
                                let _ = ack.send(());
                            }
                            Wake::Request(Request::Shutdown(ack)) => {
                                return self.finish(Some(ack)).await;
                            }
                            Wake::Closed => return self.finish(None).await,
                        }
                    } else {
                        tracing::error!(reason = %reason, "sidecar_gave_up");
                        self.update(|s| {
                            s.state = SidecarState::Failed;
                            s.last_error = Some(reason.clone());
                        });
                        match requests.recv().await {
                            Some(Request::Restart(ack)) => {
                                self.tracker.reset();
                                self.update(|s| s.state = SidecarState::Restarting);
                                let _ = ack.send(());
                            }
                            Some(Request::Shutdown(ack)) => return self.finish(Some(ack)).await,
                            None => return self.finish(None).await,
                        }
                    }
                }
            }
        }
    }

    async fn finish(&mut self, ack: Option<oneshot::Sender<()>>) {
        self.stop_process(true).await;
        self.update(|s| {
            s.state = SidecarState::Stopped;
            s.pid = None;
            s.port = None;
        });
        tracing::info!("sidecar_stopped");
        if let Some(ack) = ack {
            let _ = ack.send(());
        }
    }

    // ---------------------------------------------------------------- spawned mode

    async fn start(&mut self, command: &LaunchCommand) -> Result<(), SidecarError> {
        self.update(|s| {
            s.state = SidecarState::Starting;
            s.pid = None;
            s.port = None;
        });
        tracing::info!(program = %command.program.display(), args = ?command.args, "sidecar_spawn");
        if let Some(loader) = &self.config.secrets_loader {
            self.config.secrets = (loader.0)();
        }

        let token = generate_token();
        let mut cmd = Command::new(&command.program);
        cmd.args(&command.args)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .kill_on_drop(true)
            .env("PYTHONUTF8", "1")
            .env("PYTHONIOENCODING", "utf-8")
            .env("PYTHONUNBUFFERED", "1");
        if let Some(cwd) = &command.cwd {
            cmd.current_dir(cwd);
        }
        #[cfg(windows)]
        cmd.creation_flags(CREATE_NO_WINDOW);

        let mut child = cmd.spawn().map_err(SidecarError::Spawn)?;
        #[cfg(windows)]
        let job = {
            let job = JobObject::kill_on_close()?;
            if let Some(handle) = child.raw_handle() {
                job.assign(handle)?;
            }
            job
        };
        let missing =
            |name: &str| SidecarError::Launch(format!("không mở được {name} của backend"));
        let stdin = child.stdin.take().ok_or_else(|| missing("stdin"))?;
        let stdout = child.stdout.take().ok_or_else(|| missing("stdout"))?;
        let stderr = child.stderr.take().ok_or_else(|| missing("stderr"))?;
        let stderr_tail = Arc::new(Mutex::new(VecDeque::with_capacity(STDERR_TAIL_LINES)));
        tokio::spawn(pump_stderr(stderr, Arc::clone(&stderr_tail)));

        let mut process = ManagedProcess {
            child,
            stdin: Some(stdin),
            #[cfg(windows)]
            job: Some(job),
            stderr_tail,
        };

        match self.handshake(&mut process, stdout, &token).await {
            Ok((handshake, client)) => {
                let port = i64::from(handshake_port(&handshake).unwrap_or_default());
                self.endpoint.send_replace(Some(client.endpoint().clone()));
                self.client = Some(client);
                self.process = Some(process);
                self.update(|s| {
                    s.state = SidecarState::Ready;
                    s.pid = Some(handshake.pid);
                    s.port = Some(port);
                    s.version = Some(handshake.version.clone());
                    s.last_error = None;
                });
                tracing::info!(pid = handshake.pid, port, "sidecar_ready");
                Ok(())
            }
            Err(err) => {
                kill_tree(&mut process).await;
                Err(err)
            }
        }
    }

    async fn handshake(
        &self,
        process: &mut ManagedProcess,
        stdout: ChildStdout,
        token: &str,
    ) -> Result<(Handshake, BackendClient), SidecarError> {
        let line = self.bootstrap_line(token)?;
        let stdin = process
            .stdin
            .as_mut()
            .ok_or_else(|| SidecarError::Launch("stdin đã đóng".to_owned()))?;
        stdin.write_all(line.as_bytes()).await?;
        stdin.flush().await?;

        let timeout = self.config.handshake_timeout;
        let ready = match tokio::time::timeout(timeout, read_ready(stdout)).await {
            Err(_) => return Err(SidecarError::HandshakeTimeout(timeout)),
            Ok(result) => result?,
        };
        let Some((handshake, reader)) = ready else {
            // stdout closed before the ready line: the process is exiting.
            let code = tokio::time::timeout(Duration::from_secs(2), process.child.wait())
                .await
                .ok()
                .and_then(Result::ok)
                .and_then(|status| status.code());
            return Err(SidecarError::ExitedEarly {
                code,
                stderr_tail: tail_text(&process.stderr_tail),
            });
        };
        tokio::spawn(drain_stdout(reader));

        let endpoint = BackendEndpoint {
            base_url: format!("http://127.0.0.1:{}", handshake_port(&handshake)?),
            token: token.to_owned(),
        };
        let client = BackendClient::new(self.http.clone(), endpoint);
        client.health().await.map_err(|e| {
            SidecarError::InvalidHandshake(format!("health check sau handshake thất bại: {e}"))
        })?;
        Ok((handshake, client))
    }

    /// Build the bootstrap line and round-trip it through the generated `BootstrapMessage` type,
    /// so any drift from the Python contract fails here instead of inside the sidecar.
    fn bootstrap_line(&self, token: &str) -> Result<String, SidecarError> {
        let value = json!({
            "protocol": PROTOCOL_VERSION,
            "auth_token": token,
            "data_dir": self.config.data_dir.display().to_string(),
            "config_path": self.config.config_path.as_ref().map(|p| p.display().to_string()),
            "log_level": self.config.log_level,
            "secrets": self.config.secrets,
        });
        let message: BootstrapMessage = serde_json::from_value(value)?;
        let mut line = serde_json::to_string(&message)?;
        line.push('\n');
        Ok(line)
    }

    async fn monitor(&mut self, requests: &mut mpsc::Receiver<Request>) -> Exit {
        let mut ticker = tokio::time::interval(self.config.health_interval);
        ticker.set_missed_tick_behavior(MissedTickBehavior::Delay);
        ticker.tick().await; // completes immediately; health was just verified
        let mut failures: u32 = 0;
        loop {
            let Some(process) = self.process.as_mut() else {
                return Exit::Failure("mất tiến trình backend".to_owned());
            };
            tokio::select! {
                request = requests.recv() => {
                    return match request {
                        Some(Request::Restart(ack)) => Exit::Restart(ack),
                        Some(Request::Shutdown(ack)) => Exit::Shutdown(Some(ack)),
                        None => Exit::Shutdown(None),
                    };
                }
                status = process.child.wait() => {
                    let detail = match status {
                        Ok(status) => format!("backend đã thoát ({status})"),
                        Err(e) => format!("lỗi khi chờ tiến trình backend: {e}"),
                    };
                    return Exit::Failure(with_tail(detail, &process.stderr_tail));
                }
                _ = ticker.tick() => {}
            }

            let Some(client) = self.client.clone() else {
                return Exit::Failure("mất kết nối backend".to_owned());
            };
            match client.health().await {
                Ok(_) => {
                    if failures > 0 {
                        failures = 0;
                        self.update(|s| {
                            s.state = SidecarState::Ready;
                            s.last_error = None;
                        });
                    }
                }
                Err(err) => {
                    failures += 1;
                    tracing::warn!(failures, error = %err, "health_check_failed");
                    self.update(|s| {
                        s.state = SidecarState::Degraded;
                        s.last_error = Some(err.to_string());
                    });
                    if failures >= self.config.failures_before_restart {
                        return Exit::Failure(format!(
                            "health check thất bại {failures} lần liên tiếp: {err}"
                        ));
                    }
                }
            }
        }
    }

    async fn stop_process(&mut self, graceful: bool) {
        let client = self.client.take();
        self.endpoint.send_replace(None);
        let Some(mut process) = self.process.take() else {
            return;
        };
        if graceful
            && let Some(client) = client
            && let Err(err) = client.shutdown().await
        {
            tracing::debug!(error = %err, "graceful_shutdown_request_failed");
        }
        drop(process.stdin.take()); // EOF on the lifeline → the sidecar exits by itself
        let exited = tokio::time::timeout(self.config.shutdown_grace, process.child.wait())
            .await
            .is_ok();
        if !exited {
            tracing::warn!("sidecar_force_kill");
        }
        kill_tree(&mut process).await;
    }

    // ---------------------------------------------------------------- attached mode (dev)

    async fn run_attached(
        &mut self,
        endpoint: BackendEndpoint,
        requests: &mut mpsc::Receiver<Request>,
    ) -> Exit {
        let client = BackendClient::new(self.http.clone(), endpoint.clone());
        let port = port_of(&endpoint.base_url);
        self.client = Some(client.clone());
        self.endpoint.send_replace(Some(endpoint));
        let mut ticker = tokio::time::interval(self.config.health_interval);
        ticker.set_missed_tick_behavior(MissedTickBehavior::Delay);
        ticker.tick().await;
        loop {
            match client.health().await {
                Ok(health) => self.update(|s| {
                    s.state = SidecarState::Ready;
                    s.version = Some(health.version.clone());
                    s.port = port;
                    s.last_error = None;
                }),
                Err(err) => self.update(|s| {
                    s.state = SidecarState::Degraded;
                    s.last_error = Some(err.to_string());
                }),
            }
            tokio::select! {
                request = requests.recv() => match request {
                    // Nothing to restart: re-check health right away.
                    Some(Request::Restart(ack)) => { let _ = ack.send(()); }
                    Some(Request::Shutdown(ack)) => return Exit::Shutdown(Some(ack)),
                    None => return Exit::Shutdown(None),
                },
                _ = ticker.tick() => {}
            }
        }
    }

    // ---------------------------------------------------------------- status

    fn update(&self, change: impl FnOnce(&mut SidecarStatus)) {
        let mut snapshot = None;
        self.status.send_modify(|status| {
            let before = status.state;
            change(status);
            if before != status.state {
                if is_valid_transition(before, status.state) {
                    tracing::info!(from = ?before, to = ?status.state, "sidecar_state");
                } else {
                    tracing::warn!(from = ?before, to = ?status.state, "unexpected_sidecar_transition");
                }
            }
            snapshot = Some(status.clone());
        });
        if let Some(status) = snapshot {
            (self.listener)(&status);
        }
    }
}

async fn wait_or_request(delay: Duration, requests: &mut mpsc::Receiver<Request>) -> Wake {
    tokio::select! {
        () = tokio::time::sleep(delay) => Wake::Elapsed,
        request = requests.recv() => request.map_or(Wake::Closed, Wake::Request),
    }
}

/// Kill the whole process tree: the job on Windows (uv/bootloader + python), else the child.
async fn kill_tree(process: &mut ManagedProcess) {
    #[cfg(windows)]
    if let Some(job) = process.job.take()
        && let Err(err) = job.terminate(1)
    {
        tracing::warn!(error = %err, "terminate_job_failed");
    }
    let _ = process.child.start_kill();
    let _ = tokio::time::timeout(Duration::from_secs(2), process.child.wait()).await;
}

type ReadyReader = BufReader<ChildStdout>;

/// Read stdout lines until the ready line. `Ok(None)` means stdout closed first.
async fn read_ready(stdout: ChildStdout) -> Result<Option<(Handshake, ReadyReader)>, SidecarError> {
    let mut reader = BufReader::new(stdout);
    let mut buf = Vec::new();
    loop {
        buf.clear();
        if reader.read_until(b'\n', &mut buf).await? == 0 {
            return Ok(None);
        }
        let line = String::from_utf8_lossy(&buf);
        if let Some(handshake) = parse_ready_line(&line)? {
            return Ok(Some((handshake, reader)));
        }
        tracing::warn!(target: "spinx_backend", line = %line.trim_end(), "stdout_before_ready");
    }
}

/// stdout is reserved for the handshake; anything after it is logged and discarded.
async fn drain_stdout(mut reader: ReadyReader) {
    let mut buf = Vec::new();
    loop {
        buf.clear();
        match reader.read_until(b'\n', &mut buf).await {
            Ok(0) | Err(_) => break,
            Ok(_) => {
                let line = String::from_utf8_lossy(&buf);
                tracing::warn!(target: "spinx_backend", line = %line.trim_end(), "unexpected_stdout");
            }
        }
    }
}

/// Forward the sidecar's JSON log lines into the app log and keep the last few for errors.
async fn pump_stderr(stderr: impl AsyncRead + Unpin, tail: Arc<Mutex<VecDeque<String>>>) {
    let mut reader = BufReader::new(stderr);
    let mut buf = Vec::new();
    loop {
        buf.clear();
        match reader.read_until(b'\n', &mut buf).await {
            Ok(0) | Err(_) => break,
            Ok(_) => {
                let line = String::from_utf8_lossy(&buf).trim_end().to_owned();
                if line.is_empty() {
                    continue;
                }
                forward_backend_log(&line);
                let mut tail = tail.lock().unwrap_or_else(PoisonError::into_inner);
                if tail.len() == STDERR_TAIL_LINES {
                    tail.pop_front();
                }
                tail.push_back(line);
            }
        }
    }
}

/// A sidecar log line: structlog JSON (`event`, `level`, other keys) or plain text.
#[derive(Debug, PartialEq, Eq)]
struct BackendLogLine {
    level: tracing::Level,
    event: String,
    /// Remaining keys as compact JSON (without `event`, `level`, `timestamp`).
    fields: Option<String>,
}

fn parse_backend_log(line: &str) -> BackendLogLine {
    let parsed = serde_json::from_str::<serde_json::Map<String, serde_json::Value>>(line);
    let Ok(mut object) = parsed else {
        return BackendLogLine {
            level: tracing::Level::INFO,
            event: line.to_owned(),
            fields: None,
        };
    };
    let text = |value: Option<serde_json::Value>| match value {
        Some(serde_json::Value::String(s)) => Some(s),
        Some(other) => Some(other.to_string()),
        None => None,
    };
    let event = text(object.remove("event")).unwrap_or_default();
    let level = match text(object.remove("level")).as_deref() {
        Some("debug") => tracing::Level::DEBUG,
        Some("warning" | "warn") => tracing::Level::WARN,
        Some("error" | "critical" | "exception") => tracing::Level::ERROR,
        _ => tracing::Level::INFO,
    };
    object.remove("timestamp");
    let fields = (!object.is_empty()).then(|| serde_json::Value::Object(object).to_string());
    BackendLogLine {
        level,
        event,
        fields,
    }
}

/// Re-emit a sidecar log line under the `spinx_backend` target, keeping its level.
fn forward_backend_log(line: &str) {
    let BackendLogLine {
        level,
        event,
        fields,
    } = parse_backend_log(line);
    let fields = fields.unwrap_or_default();
    match level {
        tracing::Level::ERROR => {
            tracing::error!(target: "spinx_backend", backend = %fields, "{event}")
        }
        tracing::Level::WARN => {
            tracing::warn!(target: "spinx_backend", backend = %fields, "{event}")
        }
        tracing::Level::DEBUG | tracing::Level::TRACE => {
            tracing::debug!(target: "spinx_backend", backend = %fields, "{event}");
        }
        _ => tracing::info!(target: "spinx_backend", backend = %fields, "{event}"),
    }
}

fn tail_text(tail: &Mutex<VecDeque<String>>) -> String {
    let tail = tail.lock().unwrap_or_else(PoisonError::into_inner);
    let text = tail
        .iter()
        .rev()
        .take(8)
        .rev()
        .cloned()
        .collect::<Vec<_>>()
        .join("\n");
    let skip = text.chars().count().saturating_sub(2000);
    text.chars().skip(skip).collect()
}

fn with_tail(detail: String, tail: &Mutex<VecDeque<String>>) -> String {
    let tail = tail_text(tail);
    if tail.is_empty() {
        detail
    } else {
        format!("{detail}. stderr: {tail}")
    }
}

fn generate_token() -> String {
    let bytes: [u8; 32] = rand::random();
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

fn port_of(base_url: &str) -> Option<i64> {
    base_url
        .rsplit(':')
        .next()?
        .parse::<u16>()
        .ok()
        .map(i64::from)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn policy() -> RestartPolicy {
        RestartPolicy {
            base_delay: Duration::from_secs(1),
            max_delay: Duration::from_secs(5),
            window: Duration::from_secs(60),
            max_restarts_in_window: 4,
        }
    }

    #[test]
    fn backoff_doubles_and_caps() {
        let mut tracker = RestartTracker::new(policy());
        let t0 = Instant::now();
        let delays: Vec<_> = (0..4)
            .map(|i| tracker.next_delay(t0 + Duration::from_secs(i)).unwrap())
            .collect();
        assert_eq!(
            delays,
            [1, 2, 4, 5].map(Duration::from_secs).to_vec(),
            "1s, 2s, 4s then capped at 5s"
        );
    }

    #[test]
    fn budget_exhausted_then_window_slides() {
        let mut tracker = RestartTracker::new(policy());
        let t0 = Instant::now();
        for i in 0..4 {
            assert!(tracker.next_delay(t0 + Duration::from_secs(i)).is_some());
        }
        assert_eq!(tracker.next_delay(t0 + Duration::from_secs(10)), None);
        // 61s later the oldest attempts have left the window.
        assert!(tracker.next_delay(t0 + Duration::from_secs(62)).is_some());
    }

    #[test]
    fn reset_restores_budget_and_base_delay() {
        let mut tracker = RestartTracker::new(policy());
        let t0 = Instant::now();
        for i in 0..4 {
            tracker.next_delay(t0 + Duration::from_secs(i));
        }
        tracker.reset();
        assert_eq!(tracker.next_delay(t0), Some(Duration::from_secs(1)));
    }

    #[test]
    fn state_machine_transitions() {
        use SidecarState::*;
        assert!(is_valid_transition(Starting, Ready));
        assert!(is_valid_transition(Ready, Degraded));
        assert!(is_valid_transition(Degraded, Ready));
        assert!(is_valid_transition(Ready, Restarting));
        assert!(is_valid_transition(Restarting, Starting));
        assert!(is_valid_transition(Restarting, Failed));
        assert!(is_valid_transition(Failed, Restarting));
        assert!(is_valid_transition(Ready, Stopped));
        assert!(is_valid_transition(Ready, Ready));
        assert!(!is_valid_transition(Stopped, Starting));
        assert!(!is_valid_transition(Failed, Ready));
        assert!(!is_valid_transition(Ready, Starting));
    }

    #[test]
    fn token_is_64_hex_chars() {
        let token = generate_token();
        assert_eq!(token.len(), 64);
        assert!(token.chars().all(|c| c.is_ascii_hexdigit()));
        assert_ne!(token, generate_token());
    }

    #[test]
    fn backend_log_lines_keep_level_and_fields() {
        let line = r#"{"event": "tool_failed", "level": "warning", "timestamp": "t", "tool": "x"}"#;
        assert_eq!(
            parse_backend_log(line),
            BackendLogLine {
                level: tracing::Level::WARN,
                event: "tool_failed".to_owned(),
                fields: Some(r#"{"tool":"x"}"#.to_owned()),
            }
        );
        let plain = parse_backend_log("Traceback (most recent call last):");
        assert_eq!(plain.level, tracing::Level::INFO);
        assert_eq!(plain.event, "Traceback (most recent call last):");
        assert_eq!(plain.fields, None);
        let bare = parse_backend_log(r#"{"event": "Started", "level": "info", "timestamp": "t"}"#);
        assert_eq!(bare.fields, None);
    }

    #[test]
    fn port_parsing() {
        assert_eq!(port_of("http://127.0.0.1:8765"), Some(8765));
        assert_eq!(port_of("http://127.0.0.1"), None);
    }

    #[test]
    fn bootstrap_line_matches_contract() {
        let mut config = SupervisorConfig::new(
            LaunchMode::Spawn(super::super::launch::dev_command()),
            PathBuf::from(r"C:\data\spinx"),
            ProviderSecrets {
                anthropic_api_key: Some("sk-test".to_owned()),
                embedding_api_key: None,
                dnse_api_key: None,
                dnse_api_secret: None,
                team_server_token: None,
            },
        );
        config.log_level = LogLevel::Debug;
        let (status, _) = watch::channel(SidecarStatus {
            state: SidecarState::Starting,
            mode: SidecarMode::Spawned,
            pid: None,
            port: None,
            version: None,
            restarts: 0,
            last_error: None,
        });
        let supervisor = Supervisor {
            tracker: RestartTracker::new(config.restart),
            config,
            http: build_http_client().unwrap(),
            status,
            endpoint: watch::channel(None).0,
            listener: Arc::new(|_| {}),
            process: None,
            client: None,
        };
        let line = supervisor.bootstrap_line(&"a".repeat(64)).unwrap();
        assert!(line.ends_with('\n') && !line.trim_end().contains('\n'));
        let value: serde_json::Value = serde_json::from_str(&line).unwrap();
        assert_eq!(value["protocol"], 1);
        assert_eq!(value["data_dir"], r"C:\data\spinx");
        assert_eq!(value["log_level"], "DEBUG");
        assert_eq!(value["secrets"]["anthropic_api_key"], "sk-test");

        assert!(matches!(
            supervisor.bootstrap_line("too-short"),
            Err(SidecarError::Bootstrap(_))
        ));
    }
}
