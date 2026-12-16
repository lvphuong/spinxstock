//! Provider API keys from Windows Credential Manager (never stored in config files).
//!
//! Phase 1 only reads them; the settings screen that writes them arrives in Phase 4.

use keyring::Entry;

use crate::contracts::ProviderSecrets;

pub const SERVICE: &str = "com.spinxstock.app";
pub const ANTHROPIC_ACCOUNT: &str = "anthropic_api_key";
pub const EMBEDDING_ACCOUNT: &str = "embedding_api_key";

pub fn load_provider_secrets() -> ProviderSecrets {
    ProviderSecrets {
        anthropic_api_key: read(ANTHROPIC_ACCOUNT),
        embedding_api_key: read(EMBEDDING_ACCOUNT),
    }
}

fn read(account: &str) -> Option<String> {
    match Entry::new(SERVICE, account).and_then(|entry| entry.get_password()) {
        Ok(value) if !value.trim().is_empty() => Some(value),
        Ok(_) | Err(keyring::Error::NoEntry) => None,
        Err(err) => {
            tracing::warn!(account, error = %err, "keyring_read_failed");
            None
        }
    }
}
