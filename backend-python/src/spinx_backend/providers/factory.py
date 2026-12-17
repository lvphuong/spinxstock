"""Build the configured LLM and embedding providers from settings and secrets."""

from __future__ import annotations

from dataclasses import dataclass

from spinx_backend.config import AppSettings, Effort
from spinx_backend.providers.embeddings.base import EmbeddingProvider
from spinx_backend.providers.embeddings.ollama import OllamaEmbeddings
from spinx_backend.providers.embeddings.voyage import VoyageEmbeddings
from spinx_backend.providers.llm.base import LLMProvider
from spinx_backend.providers.llm.ollama import OllamaProvider
from spinx_backend.runtime_secrets import Secrets


@dataclass(frozen=True, slots=True)
class AgentConfig:
    """Resolved settings for one agent run (global [llm] overridden by [agents.<name>])."""

    provider: str
    model: str
    effort: Effort
    max_tokens: int
    max_turns: int


def resolve_agent(settings: AppSettings, profile: str | None) -> AgentConfig:
    llm = settings.llm
    override = settings.agents.get(profile) if profile else None
    provider = (override.provider if override and override.provider else None) or llm.provider
    default_model = llm.model if provider == "anthropic" else llm.local_model
    return AgentConfig(
        provider=provider,
        model=(override.model if override and override.model else None) or default_model,
        effort=(override.effort if override and override.effort else None) or llm.effort,
        max_tokens=(override.max_tokens if override and override.max_tokens else None)
        or llm.max_tokens,
        max_turns=llm.max_agent_turns,
    )


def build_llm(settings: AppSettings, secrets: Secrets, provider: str) -> LLMProvider:
    if provider == "local":
        return OllamaProvider(settings.llm.local_base_url, num_ctx=settings.llm.local_num_ctx)
    # imported on first use: the SDK takes ~2 s to import, which would delay sidecar startup
    from spinx_backend.providers.llm.anthropic_provider import AnthropicProvider

    return AnthropicProvider(secrets.anthropic_api_key, fallbacks=settings.llm.fallbacks)


def build_embeddings(settings: AppSettings, secrets: Secrets) -> EmbeddingProvider | None:
    """``None`` when the API provider is chosen but no key was entered (search falls back to
    keyword matching only)."""
    emb = settings.embeddings
    if emb.provider == "api":
        if secrets.embedding_api_key is None:
            return None
        return VoyageEmbeddings(secrets.embedding_api_key, model=emb.api_model, dim=emb.api_dim)
    return OllamaEmbeddings(emb.local_model, base_url=emb.local_base_url)
