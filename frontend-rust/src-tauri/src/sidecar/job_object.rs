//! Windows Job Object that kills the whole sidecar process tree when the app goes away.
//!
//! In development the sidecar is `uv` → `python`; packaged it is a PyInstaller bootloader →
//! `python`. Killing only the direct child would orphan the grandchild, so the child is placed in
//! a job with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`: when the last job handle closes (normal drop
//! or an app crash), Windows terminates every process in the job.

use std::ffi::c_void;
use std::mem::size_of;

use windows::Win32::Foundation::{CloseHandle, HANDLE, WAIT_OBJECT_0, WAIT_TIMEOUT};
use windows::Win32::System::JobObjects::{
    AssignProcessToJobObject, CreateJobObjectW, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
    JOBOBJECT_EXTENDED_LIMIT_INFORMATION, JobObjectExtendedLimitInformation,
    SetInformationJobObject, TerminateJobObject,
};
use windows::Win32::System::Threading::{
    OpenProcess, PROCESS_QUERY_LIMITED_INFORMATION, PROCESS_SYNCHRONIZE, WaitForSingleObject,
};
use windows::core::PCWSTR;

use crate::error::SidecarError;

pub struct JobObject {
    handle: HANDLE,
}

// SAFETY: a job handle is a kernel object handle; Win32 job APIs are thread-safe.
unsafe impl Send for JobObject {}
// SAFETY: see above; the handle is only read after construction.
unsafe impl Sync for JobObject {}

impl JobObject {
    pub fn kill_on_close() -> Result<Self, SidecarError> {
        // SAFETY: plain Win32 calls with valid arguments; the handle is owned by `JobObject`.
        unsafe {
            let handle = CreateJobObjectW(None, PCWSTR::null())
                .map_err(|e| SidecarError::JobObject(format!("CreateJobObjectW: {e}")))?;
            let job = Self { handle };
            let mut info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
            info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
            SetInformationJobObject(
                job.handle,
                JobObjectExtendedLimitInformation,
                (&raw const info).cast::<c_void>(),
                u32::try_from(size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>())
                    .expect("struct size fits in u32"),
            )
            .map_err(|e| SidecarError::JobObject(format!("SetInformationJobObject: {e}")))?;
            Ok(job)
        }
    }

    /// Put a process (by its raw handle) into the job. Its future children join automatically.
    pub fn assign(&self, process: *mut c_void) -> Result<(), SidecarError> {
        // SAFETY: `process` is a live process handle owned by the tokio `Child`.
        unsafe { AssignProcessToJobObject(self.handle, HANDLE(process)) }
            .map_err(|e| SidecarError::JobObject(format!("AssignProcessToJobObject: {e}")))
    }

    /// Kill every process in the job immediately.
    pub fn terminate(&self, exit_code: u32) -> Result<(), SidecarError> {
        // SAFETY: valid job handle.
        unsafe { TerminateJobObject(self.handle, exit_code) }
            .map_err(|e| SidecarError::JobObject(format!("TerminateJobObject: {e}")))
    }
}

impl Drop for JobObject {
    fn drop(&mut self) {
        // SAFETY: we own the handle; closing it kills remaining processes (KILL_ON_JOB_CLOSE).
        unsafe {
            let _ = CloseHandle(self.handle);
        }
    }
}

/// Whether a process with this pid is still running (used by tests and diagnostics).
pub fn process_alive(pid: u32) -> bool {
    // SAFETY: plain Win32 calls; the handle is closed before returning.
    unsafe {
        let Ok(handle) = OpenProcess(
            PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_SYNCHRONIZE,
            false,
            pid,
        ) else {
            return false;
        };
        let state = WaitForSingleObject(handle, 0);
        let _ = CloseHandle(handle);
        match state {
            WAIT_TIMEOUT => true,
            WAIT_OBJECT_0 => false,
            _ => false,
        }
    }
}
