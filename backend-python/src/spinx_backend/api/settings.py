"""Settings screen: read and save the editable sections of ``settings.toml``.

API keys are not settings: the Rust core stores them in Windows Credential Manager and passes
them in the bootstrap message, so changing one restarts the sidecar.
"""

from __future__ import annotations

from fastapi import APIRouter

from spinx_backend.api.deps import RuntimeDep
from spinx_backend.config import (
    AppSettings,
    EmbeddingSettings,
    LLMSettings,
    MarketSettings,
    RagSettings,
    SettingsFileError,
    env_overrides,
    save_settings_sections,
)
from spinx_backend.contracts.common import ErrorCode
from spinx_backend.contracts.settings import EditableSettings, SettingsView
from spinx_backend.errors import ApiError
from spinx_backend.runtime import Runtime

router = APIRouter(prefix="/v1/settings", tags=["settings"])


def _editable(settings: AppSettings) -> EditableSettings:
    return EditableSettings(
        llm=settings.llm, embeddings=settings.embeddings, rag=settings.rag, market=settings.market
    )


def _view(runtime: Runtime) -> SettingsView:
    return SettingsView(
        settings=_editable(runtime.settings),
        defaults=EditableSettings(
            llm=LLMSettings(),
            embeddings=EmbeddingSettings(),
            rag=RagSettings(),
            market=MarketSettings(),
        ),
        env_overrides=env_overrides(),
        config_path=str(runtime.config_path or ""),
        data_dir=str(runtime.data_dir),
        vector_models=runtime.chunks().vector_models(),
    )


@router.get("", response_model=SettingsView)
async def get_settings(runtime: RuntimeDep) -> SettingsView:
    return _view(runtime)


@router.put("", response_model=SettingsView)
async def save_settings(body: EditableSettings, runtime: RuntimeDep) -> SettingsView:
    """Writes the sections (only values that differ from the defaults) and reloads them; the
    next run uses the new providers, a run in progress keeps the old ones."""
    if runtime.config_path is None:
        raise ApiError(422, ErrorCode.VALIDATION_ERROR, "Backend chạy không có file cấu hình")
    try:
        save_settings_sections(
            runtime.config_path,
            {
                "llm": body.llm,
                "embeddings": body.embeddings,
                "rag": body.rag,
                "market": body.market,
            },
        )
        runtime.reload_settings()
    except SettingsFileError as exc:
        raise ApiError(422, ErrorCode.VALIDATION_ERROR, str(exc)) from exc
    return _view(runtime)
