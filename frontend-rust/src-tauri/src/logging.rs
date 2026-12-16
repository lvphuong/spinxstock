//! Tracing setup: JSON lines in `<data_dir>/logs/app.YYYY-MM-DD.log` (14 days kept), plus a
//! human-readable stdout layer in debug builds. The sidecar's stderr is forwarded here under the
//! `spinx_backend` target. Filter with `SPINX_LOG` (e.g. `SPINX_LOG=debug`).

use std::path::Path;

use tracing_appender::non_blocking::WorkerGuard;
use tracing_appender::rolling::{Builder, Rotation};
use tracing_subscriber::layer::SubscriberExt;
use tracing_subscriber::util::SubscriberInitExt;
use tracing_subscriber::{EnvFilter, Layer, fmt};

pub fn init(log_dir: &Path) -> anyhow::Result<WorkerGuard> {
    std::fs::create_dir_all(log_dir)?;
    let appender = Builder::new()
        .rotation(Rotation::DAILY)
        .filename_prefix("app")
        .filename_suffix("log")
        .max_log_files(14)
        .build(log_dir)?;
    let (writer, guard) = tracing_appender::non_blocking(appender);

    let filter = EnvFilter::try_from_env("SPINX_LOG").unwrap_or_else(|_| EnvFilter::new("info"));
    let file_layer = fmt::layer()
        .json()
        .with_writer(writer)
        .with_current_span(false)
        .with_target(true);
    let stdout_layer = cfg!(debug_assertions).then(|| fmt::layer().with_target(true).boxed());

    tracing_subscriber::registry()
        .with(filter)
        .with(file_layer)
        .with(stdout_layer)
        .try_init()?;
    Ok(guard)
}
