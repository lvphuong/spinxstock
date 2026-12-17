//! Decides how to reach the Python backend: spawn it (dev or packaged) or attach to one.

use std::path::{Path, PathBuf};

use crate::error::SidecarError;

/// JSON array with the full command line, e.g. `["C:\\py\\python.exe","-m","spinx_backend"]`.
pub const ENV_BACKEND_CMD: &str = "SPINX_BACKEND_CMD";
/// Attach mode: base URL of a backend started by hand (must be loopback).
pub const ENV_BACKEND_URL: &str = "SPINX_BACKEND_URL";
/// Attach mode: bearer token of that backend (>= 32 characters).
pub const ENV_BACKEND_TOKEN: &str = "SPINX_BACKEND_TOKEN";

/// Folder of the PyInstaller (one-folder) sidecar inside the app's resource directory: the
/// bundle ships `backend-python/dist/spinx-backend/` there (see `tauri.release.conf.json`).
pub const PACKAGED_SIDECAR_DIR: &str = "sidecar";
/// Executable inside [`PACKAGED_SIDECAR_DIR`].
#[cfg(windows)]
pub const PACKAGED_SIDECAR: &str = "spinx-backend.exe";
#[cfg(not(windows))]
pub const PACKAGED_SIDECAR: &str = "spinx-backend";

const MIN_TOKEN_LEN: usize = 32;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct LaunchCommand {
    pub program: PathBuf,
    pub args: Vec<String>,
    pub cwd: Option<PathBuf>,
}

/// Address and credential of a running backend.
#[derive(Clone, PartialEq, Eq)]
pub struct BackendEndpoint {
    pub base_url: String,
    pub token: String,
}

impl std::fmt::Debug for BackendEndpoint {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("BackendEndpoint")
            .field("base_url", &self.base_url)
            .field("token", &"<redacted>")
            .finish()
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum LaunchMode {
    Spawn(LaunchCommand),
    Attach(BackendEndpoint),
}

/// Resolve the launch mode from environment overrides, then build type.
///
/// `env` is injected so the logic is testable without touching the process environment;
/// `resource_dir` is the app's resource directory (where the packaged sidecar lives).
pub fn resolve(
    env: impl Fn(&str) -> Option<String>,
    resource_dir: Option<&Path>,
) -> Result<LaunchMode, SidecarError> {
    let non_empty = |key: &str| env(key).filter(|v| !v.trim().is_empty());

    match (non_empty(ENV_BACKEND_URL), non_empty(ENV_BACKEND_TOKEN)) {
        (Some(url), Some(token)) => return attach(url, token).map(LaunchMode::Attach),
        (Some(_), None) | (None, Some(_)) => {
            return Err(SidecarError::Launch(format!(
                "cần đặt cả {ENV_BACKEND_URL} và {ENV_BACKEND_TOKEN} để dùng chế độ attach"
            )));
        }
        (None, None) => {}
    }

    if let Some(raw) = non_empty(ENV_BACKEND_CMD) {
        return parse_command_override(&raw).map(LaunchMode::Spawn);
    }

    if cfg!(debug_assertions) {
        return Ok(LaunchMode::Spawn(dev_command()));
    }

    let resource_dir = resource_dir.ok_or_else(|| {
        SidecarError::Launch("không xác định được thư mục tài nguyên của ứng dụng".to_owned())
    })?;
    packaged_command(resource_dir).map(LaunchMode::Spawn)
}

/// Release build: the PyInstaller sidecar shipped in the resource directory.
pub fn packaged_command(resource_dir: &Path) -> Result<LaunchCommand, SidecarError> {
    let dir = strip_verbatim_prefix(resource_dir.join(PACKAGED_SIDECAR_DIR));
    let program = dir.join(PACKAGED_SIDECAR);
    if !program.is_file() {
        return Err(SidecarError::Launch(format!(
            "không tìm thấy sidecar đóng gói tại {}",
            program.display()
        )));
    }
    Ok(LaunchCommand {
        program,
        args: Vec::new(),
        cwd: Some(dir),
    })
}

/// Development: run the backend from the monorepo through `uv`.
pub fn dev_command() -> LaunchCommand {
    let backend_dir = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("..")
        .join("..")
        .join("backend-python");
    let backend_dir = backend_dir.canonicalize().unwrap_or(backend_dir);
    let backend_dir = strip_verbatim_prefix(backend_dir);
    LaunchCommand {
        program: PathBuf::from("uv"),
        args: vec![
            "run".to_owned(),
            "--project".to_owned(),
            backend_dir.display().to_string(),
            "python".to_owned(),
            "-m".to_owned(),
            "spinx_backend".to_owned(),
        ],
        cwd: Some(backend_dir),
    }
}

/// `canonicalize` on Windows returns `\\?\D:\...`, which some tools (uv, Python) mishandle.
fn strip_verbatim_prefix(path: PathBuf) -> PathBuf {
    match path.to_str().and_then(|s| s.strip_prefix(r"\\?\")) {
        Some(stripped) if !stripped.starts_with("UNC\\") => PathBuf::from(stripped),
        _ => path,
    }
}

fn parse_command_override(raw: &str) -> Result<LaunchCommand, SidecarError> {
    let parts: Vec<String> = serde_json::from_str(raw).map_err(|e| {
        SidecarError::Launch(format!(
            "{ENV_BACKEND_CMD} phải là mảng JSON các chuỗi, ví dụ [\"python\",\"-m\",\"spinx_backend\"]: {e}"
        ))
    })?;
    let mut parts = parts.into_iter();
    let program = parts
        .next()
        .filter(|p| !p.is_empty())
        .ok_or_else(|| SidecarError::Launch(format!("{ENV_BACKEND_CMD} đang rỗng")))?;
    Ok(LaunchCommand {
        program: PathBuf::from(program),
        args: parts.collect(),
        cwd: None,
    })
}

fn attach(url: String, token: String) -> Result<BackendEndpoint, SidecarError> {
    let base_url = url.trim().trim_end_matches('/').to_owned();
    let is_loopback = ["http://127.0.0.1:", "http://localhost:", "http://[::1]:"]
        .iter()
        .any(|prefix| base_url.starts_with(prefix));
    if !is_loopback {
        return Err(SidecarError::Launch(format!(
            "{ENV_BACKEND_URL} phải là địa chỉ loopback http://127.0.0.1:<port> (nhận: {base_url})"
        )));
    }
    if token.len() < MIN_TOKEN_LEN {
        return Err(SidecarError::Launch(format!(
            "{ENV_BACKEND_TOKEN} phải dài ít nhất {MIN_TOKEN_LEN} ký tự"
        )));
    }
    Ok(BackendEndpoint { base_url, token })
}

#[cfg(test)]
mod tests {
    use std::collections::HashMap;

    use super::*;

    fn env_of(pairs: &[(&str, &str)]) -> impl Fn(&str) -> Option<String> {
        let map: HashMap<String, String> = pairs
            .iter()
            .map(|(k, v)| ((*k).to_owned(), (*v).to_owned()))
            .collect();
        move |key| map.get(key).cloned()
    }

    const TOKEN: &str = "0123456789abcdef0123456789abcdef";

    #[test]
    fn attach_mode_when_url_and_token_set() {
        let mode = resolve(
            env_of(&[
                (ENV_BACKEND_URL, "http://127.0.0.1:8765/"),
                (ENV_BACKEND_TOKEN, TOKEN),
            ]),
            None,
        )
        .unwrap();
        assert_eq!(
            mode,
            LaunchMode::Attach(BackendEndpoint {
                base_url: "http://127.0.0.1:8765".to_owned(),
                token: TOKEN.to_owned()
            })
        );
    }

    #[test]
    fn attach_requires_both_variables() {
        let err = resolve(env_of(&[(ENV_BACKEND_URL, "http://127.0.0.1:1")]), None);
        assert!(matches!(err, Err(SidecarError::Launch(_))));
    }

    #[test]
    fn attach_rejects_non_loopback_and_short_token() {
        let remote = resolve(
            env_of(&[
                (ENV_BACKEND_URL, "http://example.com:80"),
                (ENV_BACKEND_TOKEN, TOKEN),
            ]),
            None,
        );
        assert!(matches!(remote, Err(SidecarError::Launch(_))));
        let short = resolve(
            env_of(&[
                (ENV_BACKEND_URL, "http://127.0.0.1:1"),
                (ENV_BACKEND_TOKEN, "short"),
            ]),
            None,
        );
        assert!(matches!(short, Err(SidecarError::Launch(_))));
    }

    #[test]
    fn command_override_is_a_json_array() {
        let mode = resolve(
            env_of(&[(
                ENV_BACKEND_CMD,
                r#"["C:\\Program Files\\Python\\python.exe","-m","spinx_backend"]"#,
            )]),
            None,
        )
        .unwrap();
        let LaunchMode::Spawn(cmd) = mode else {
            panic!("expected spawn")
        };
        assert_eq!(
            cmd.program,
            PathBuf::from(r"C:\Program Files\Python\python.exe")
        );
        assert_eq!(cmd.args, vec!["-m", "spinx_backend"]);

        let bad = resolve(env_of(&[(ENV_BACKEND_CMD, "python -m x")]), None);
        assert!(matches!(bad, Err(SidecarError::Launch(_))));
        let empty = resolve(env_of(&[(ENV_BACKEND_CMD, "[]")]), None);
        assert!(matches!(empty, Err(SidecarError::Launch(_))));
    }

    #[test]
    fn packaged_sidecar_is_found_in_the_resource_dir() {
        let root = std::env::temp_dir().join(format!("spinx-launch-test-{}", std::process::id()));
        let missing = packaged_command(&root);
        assert!(matches!(missing, Err(SidecarError::Launch(_))));

        let dir = root.join(PACKAGED_SIDECAR_DIR);
        std::fs::create_dir_all(&dir).unwrap();
        std::fs::write(dir.join(PACKAGED_SIDECAR), b"").unwrap();
        let cmd = packaged_command(&root).unwrap();
        assert_eq!(cmd.program, dir.join(PACKAGED_SIDECAR));
        assert_eq!(cmd.cwd.as_deref(), Some(dir.as_path()));
        assert!(cmd.args.is_empty());
        std::fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn debug_build_defaults_to_uv_dev_command() {
        let LaunchMode::Spawn(cmd) = resolve(env_of(&[]), None).unwrap() else {
            panic!("expected spawn")
        };
        assert_eq!(cmd.program, PathBuf::from("uv"));
        assert!(cmd.args.windows(2).any(|w| w == ["-m", "spinx_backend"]));
        let project = cmd.cwd.unwrap();
        assert!(project.join("pyproject.toml").is_file(), "{project:?}");
        assert!(!project.display().to_string().starts_with(r"\\?\"));
    }
}
