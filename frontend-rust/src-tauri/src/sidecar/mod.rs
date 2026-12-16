//! Lifecycle of the Python sidecar process.

pub mod handshake;
#[cfg(windows)]
pub mod job_object;
pub mod launch;
pub mod supervisor;

pub use supervisor::{SidecarHandle, StatusListener, SupervisorConfig};
