from __future__ import annotations

import pytest

from spinx_backend import credential_store
from spinx_backend.contracts.system import SecretAccount
from spinx_backend.credential_store import decode_blob, env_name, load_stored_secrets, target_name


def test_target_and_env_names_match_the_rust_core() -> None:
    # keyring 3 on Windows: "<user>.<service>"; SecretsLoader's env fallback: SPINX_<ACCOUNT>
    assert target_name(SecretAccount.ANTHROPIC_API_KEY) == "anthropic_api_key.com.spinxstock.app"
    assert env_name(SecretAccount.DNSE_API_SECRET) == "SPINX_DNSE_API_SECRET"


def test_decode_blob_reads_utf16le_passwords_only() -> None:
    assert decode_blob("sk-ant-ổn".encode("utf-16-le")) == "sk-ant-ổn"
    assert decode_blob(b"") is None
    assert decode_blob(b"abc") is None  # odd length: a binary secret, not a keyring password
    assert decode_blob(b"\x00\xd8\x00\x00") is None  # lone surrogate


def test_stored_value_wins_over_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    stored = {target_name(SecretAccount.ANTHROPIC_API_KEY): "from-store".encode("utf-16-le")}
    monkeypatch.setattr(credential_store, "_read_blob", stored.get)
    monkeypatch.setenv("SPINX_ANTHROPIC_API_KEY", "from-env")
    monkeypatch.setenv("SPINX_DNSE_API_KEY", "dnse-env")
    monkeypatch.delenv("SPINX_DNSE_API_SECRET", raising=False)
    monkeypatch.delenv("SPINX_EMBEDDING_API_KEY", raising=False)

    secrets = load_stored_secrets()

    assert secrets.anthropic_api_key == "from-store"
    assert secrets.dnse_api_key == "dnse-env"
    assert secrets.dnse_api_secret is None
    assert secrets.embedding_api_key is None
