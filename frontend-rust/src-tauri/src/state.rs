//! State managed by Tauri and shared with commands.

use std::sync::Mutex;

use tracing_appender::non_blocking::WorkerGuard;

use crate::sidecar::SidecarHandle;

pub struct AppState {
    pub sidecar: SidecarHandle,
}

/// Keeps the non-blocking log writer alive for the lifetime of the app.
pub struct LogGuard {
    _guard: Mutex<WorkerGuard>,
}

impl LogGuard {
    pub fn new(guard: WorkerGuard) -> Self {
        Self {
            _guard: Mutex::new(guard),
        }
    }
}
