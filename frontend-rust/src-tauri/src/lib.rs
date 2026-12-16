//! spinxstock Tauri core: supervises the Python sidecar and relays its API to the webview.

pub mod backend_client;
mod commands;
pub mod contracts;
pub mod error;
mod logging;
mod secrets;
pub mod sidecar;
pub mod sse;
mod state;

use std::path::PathBuf;
use std::sync::Arc;

use tauri::{Emitter, Manager, RunEvent};

use crate::commands::system::SIDECAR_STATUS_EVENT;
use crate::sidecar::{SidecarHandle, StatusListener, SupervisorConfig, launch};
use crate::state::{AppState, LogGuard};

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let app = tauri::Builder::default()
        .setup(|app| setup(app).map_err(Into::into))
        .invoke_handler(tauri::generate_handler![
            commands::system::sidecar_status,
            commands::system::sidecar_restart,
            commands::runs::start_run,
            commands::runs::cancel_run,
        ])
        .build(tauri::generate_context!());

    let app = match app {
        Ok(app) => app,
        Err(err) => {
            eprintln!("spinxstock: không khởi tạo được ứng dụng: {err}");
            std::process::exit(1);
        }
    };

    app.run(|handle, event| {
        if let RunEvent::Exit = event {
            if let Some(state) = handle.try_state::<AppState>() {
                let sidecar = state.sidecar.clone();
                tauri::async_runtime::block_on(async move { sidecar.shutdown().await });
            }
            tracing::info!("app_exit");
        }
    });
}

fn setup(app: &mut tauri::App) -> anyhow::Result<()> {
    let data_dir = app.path().app_data_dir()?;
    std::fs::create_dir_all(&data_dir)?;
    let guard = logging::init(&data_dir.join("logs"))?;
    app.manage(LogGuard::new(guard));
    tracing::info!(data_dir = %data_dir.display(), version = env!("CARGO_PKG_VERSION"), "app_start");

    let exe_dir: Option<PathBuf> = std::env::current_exe()
        .ok()
        .and_then(|exe| exe.parent().map(PathBuf::from));
    let launch = launch::resolve(|key| std::env::var(key).ok(), exe_dir.as_deref())?;
    tracing::info!(?launch, "sidecar_launch_mode");

    let config = SupervisorConfig::new(launch, data_dir, secrets::load_provider_secrets());
    let emitter = app.handle().clone();
    let listener: StatusListener = Arc::new(move |status| {
        if let Err(err) = emitter.emit(SIDECAR_STATUS_EVENT, status) {
            tracing::warn!(error = %err, "emit_status_failed");
        }
    });
    let sidecar = SidecarHandle::spawn(config, listener)?;
    app.manage(AppState { sidecar });
    Ok(())
}
