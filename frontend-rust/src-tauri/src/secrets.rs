//! Provider API keys in Windows Credential Manager or the macOS Keychain (never stored in config
//! files).
//!
//! The settings screen writes them through [`store`] / [`remove`]; the webview only ever sees
//! [`status`] flags, never a value. A developer can also provide them through environment
//! variables (`SPINX_<ACCOUNT>`, e.g. `SPINX_DNSE_API_KEY`), used only when the credential store
//! has no entry. The sidecar receives them in its bootstrap message, so a change takes effect
//! when the sidecar restarts.
//!
//! `SPINX_CREDENTIAL_STORE=off` (automated tests) leaves the credential store untouched: nothing
//! is read from or written to it, so only the environment variables count.
//!
//! The team server's device token (`team_server_token`, ADR 0011) is kept the same way but is not
//! one of the [`ACCOUNTS`] the settings screen lists: only sign-in stores it and sign-out removes
//! it. With the credential store off it lives in memory for the session.

use std::sync::Mutex;

use keyring::Entry;

use crate::contracts::{ProviderSecrets, SecretAccount, SecretStatus};

pub const SERVICE: &str = "com.spinxstock.app";
pub const ENV_CREDENTIAL_STORE: &str = "SPINX_CREDENTIAL_STORE";

/// False when `SPINX_CREDENTIAL_STORE=off`.
pub fn credential_store_enabled() -> bool {
    store_enabled(std::env::var(ENV_CREDENTIAL_STORE).ok().as_deref())
}

fn store_enabled(setting: Option<&str>) -> bool {
    !setting.is_some_and(|v| v.trim().eq_ignore_ascii_case("off"))
}
pub const ANTHROPIC_ACCOUNT: &str = "anthropic_api_key";
pub const EMBEDDING_ACCOUNT: &str = "embedding_api_key";
pub const DNSE_KEY_ACCOUNT: &str = "dnse_api_key";
pub const DNSE_SECRET_ACCOUNT: &str = "dnse_api_secret";
pub const TEAM_TOKEN_ACCOUNT: &str = "team_server_token";

/// The team token while the credential store is off (automated tests): this session only.
static SESSION_TEAM_TOKEN: Mutex<Option<String>> = Mutex::new(None);

pub fn load_provider_secrets() -> ProviderSecrets {
    ProviderSecrets {
        anthropic_api_key: read(ANTHROPIC_ACCOUNT),
        embedding_api_key: read(EMBEDDING_ACCOUNT),
        dnse_api_key: read(DNSE_KEY_ACCOUNT),
        dnse_api_secret: read(DNSE_SECRET_ACCOUNT),
        team_server_token: read_team_token(),
    }
}

fn session_token() -> std::sync::MutexGuard<'static, Option<String>> {
    SESSION_TEAM_TOKEN
        .lock()
        .unwrap_or_else(std::sync::PoisonError::into_inner)
}

fn read_team_token() -> Option<String> {
    if credential_store_enabled() {
        read(TEAM_TOKEN_ACCOUNT)
    } else {
        session_token()
            .clone()
            .or_else(|| env_fallback(TEAM_TOKEN_ACCOUNT, |name| std::env::var(name).ok()))
    }
}

/// Keep the device token a sign-in returned (Credential Manager, or memory when it is off).
pub fn store_team_token(token: &str) -> Result<(), SecretError> {
    let token = normalise(token)?;
    if !credential_store_enabled() {
        *session_token() = Some(token.to_owned());
        return Ok(());
    }
    Entry::new(SERVICE, TEAM_TOKEN_ACCOUNT)?.set_password(token)?;
    tracing::info!(account = TEAM_TOKEN_ACCOUNT, "secret_stored");
    Ok(())
}

pub fn remove_team_token() -> Result<(), SecretError> {
    session_token().take();
    if !credential_store_enabled() {
        return Ok(());
    }
    match Entry::new(SERVICE, TEAM_TOKEN_ACCOUNT)?.delete_credential() {
        Ok(()) | Err(keyring::Error::NoEntry) => {
            tracing::info!(account = TEAM_TOKEN_ACCOUNT, "secret_removed");
            Ok(())
        }
        Err(err) => Err(err.into()),
    }
}

pub const ACCOUNTS: [SecretAccount; 4] = [
    SecretAccount::AnthropicApiKey,
    SecretAccount::EmbeddingApiKey,
    SecretAccount::DnseApiKey,
    SecretAccount::DnseApiSecret,
];
const MAX_SECRET_BYTES: usize = 4096;

pub fn account_name(account: SecretAccount) -> &'static str {
    match account {
        SecretAccount::AnthropicApiKey => ANTHROPIC_ACCOUNT,
        SecretAccount::EmbeddingApiKey => EMBEDDING_ACCOUNT,
        SecretAccount::DnseApiKey => DNSE_KEY_ACCOUNT,
        SecretAccount::DnseApiSecret => DNSE_SECRET_ACCOUNT,
    }
}

#[derive(Debug, thiserror::Error)]
pub enum SecretError {
    #[error("giá trị trống")]
    Empty,
    #[error("giá trị quá dài")]
    TooLong,
    #[error("giá trị chứa ký tự xuống dòng hoặc ký tự điều khiển")]
    ControlCharacter,
    #[error("lỗi Windows Credential Manager: {0}")]
    Store(#[from] keyring::Error),
    #[error("Credential Manager đang tắt ({ENV_CREDENTIAL_STORE}=off)")]
    Disabled,
}

fn stored(account: &str) -> bool {
    if !credential_store_enabled() {
        return false;
    }
    match Entry::new(SERVICE, account).and_then(|entry| entry.get_password()) {
        Ok(value) => !value.trim().is_empty(),
        Err(keyring::Error::NoEntry) => false,
        Err(err) => {
            tracing::warn!(account, error = %err, "keyring_read_failed");
            false
        }
    }
}

/// Which keys are set, for the settings screen (no values).
pub fn status() -> Vec<SecretStatus> {
    ACCOUNTS
        .iter()
        .map(|&account| {
            let name = account_name(account);
            SecretStatus {
                account,
                stored: stored(name),
                from_env: env_fallback(name, |n| std::env::var(n).ok()).is_some(),
            }
        })
        .collect()
}

/// Check a value typed on the settings screen: trimmed, non-empty, one line, bounded.
pub fn normalise(value: &str) -> Result<&str, SecretError> {
    let value = value.trim();
    if value.is_empty() {
        return Err(SecretError::Empty);
    }
    if value.len() > MAX_SECRET_BYTES {
        return Err(SecretError::TooLong);
    }
    if value.chars().any(char::is_control) {
        return Err(SecretError::ControlCharacter);
    }
    Ok(value)
}

pub fn store(account: SecretAccount, value: &str) -> Result<(), SecretError> {
    let value = normalise(value)?;
    if !credential_store_enabled() {
        return Err(SecretError::Disabled);
    }
    Entry::new(SERVICE, account_name(account))?.set_password(value)?;
    tracing::info!(account = account_name(account), "secret_stored");
    Ok(())
}

pub fn remove(account: SecretAccount) -> Result<(), SecretError> {
    if !credential_store_enabled() {
        return Err(SecretError::Disabled);
    }
    match Entry::new(SERVICE, account_name(account))?.delete_credential() {
        Ok(()) | Err(keyring::Error::NoEntry) => {
            tracing::info!(account = account_name(account), "secret_removed");
            Ok(())
        }
        Err(err) => Err(err.into()),
    }
}

fn read(account: &str) -> Option<String> {
    let stored = if credential_store_enabled() {
        match Entry::new(SERVICE, account).and_then(|entry| entry.get_password()) {
            Ok(value) if !value.trim().is_empty() => Some(value),
            Ok(_) | Err(keyring::Error::NoEntry) => None,
            Err(err) => {
                tracing::warn!(account, error = %err, "keyring_read_failed");
                None
            }
        }
    } else {
        None
    };
    stored.or_else(|| env_fallback(account, |name| std::env::var(name).ok()))
}

fn env_fallback(account: &str, lookup: impl Fn(&str) -> Option<String>) -> Option<String> {
    let name = format!("SPINX_{}", account.to_ascii_uppercase());
    lookup(&name).filter(|v| !v.trim().is_empty())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn values_are_trimmed_and_checked() {
        assert_eq!(normalise("  sk-abc \n").unwrap(), "sk-abc");
        assert!(matches!(normalise("   "), Err(SecretError::Empty)));
        assert!(matches!(
            normalise("a\nb"),
            Err(SecretError::ControlCharacter)
        ));
        assert!(matches!(
            normalise(&"x".repeat(5000)),
            Err(SecretError::TooLong)
        ));
    }

    #[test]
    fn account_names_match_the_contract() {
        for account in ACCOUNTS {
            let wire = serde_json::to_value(account).unwrap();
            assert_eq!(wire, account_name(account));
        }
        // the team token is not a key the settings screen manages
        assert!(
            ACCOUNTS
                .iter()
                .all(|&a| account_name(a) != TEAM_TOKEN_ACCOUNT)
        );
    }

    #[test]
    fn credential_store_can_be_switched_off() {
        assert!(store_enabled(None));
        assert!(store_enabled(Some("on")));
        assert!(!store_enabled(Some("off")));
        assert!(!store_enabled(Some(" OFF ")));
    }

    #[test]
    fn env_fallback_uses_prefixed_upper_case_name() {
        let value = |v: &'static str| {
            move |name: &str| (name == "SPINX_DNSE_API_KEY").then(|| v.to_string())
        };
        assert_eq!(
            env_fallback(DNSE_KEY_ACCOUNT, value("abc")).as_deref(),
            Some("abc")
        );
        assert_eq!(env_fallback(DNSE_KEY_ACCOUNT, value("  ")), None);
        assert_eq!(env_fallback(DNSE_SECRET_ACCOUNT, value("abc")), None);
    }
}
