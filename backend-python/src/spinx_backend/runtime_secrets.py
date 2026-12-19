"""Provider credentials received from the Rust core (bootstrap) and kept in memory only."""

from __future__ import annotations

from dataclasses import dataclass

from pydantic import SecretStr

from spinx_contracts.system import ProviderSecrets


@dataclass(frozen=True, slots=True)
class Secrets:
    anthropic_api_key: SecretStr | None = None
    embedding_api_key: SecretStr | None = None
    dnse_api_key: SecretStr | None = None
    dnse_api_secret: SecretStr | None = None
    team_server_token: SecretStr | None = None

    @classmethod
    def from_contract(cls, secrets: ProviderSecrets) -> Secrets:
        return cls(
            anthropic_api_key=_secret(secrets.anthropic_api_key),
            embedding_api_key=_secret(secrets.embedding_api_key),
            dnse_api_key=_secret(secrets.dnse_api_key),
            dnse_api_secret=_secret(secrets.dnse_api_secret),
            team_server_token=_secret(secrets.team_server_token),
        )


def _secret(value: str | None) -> SecretStr | None:
    return SecretStr(value) if value else None
