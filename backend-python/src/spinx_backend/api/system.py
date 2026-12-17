"""Health and shutdown endpoints used by the Rust supervisor."""

from __future__ import annotations

from fastapi import APIRouter, BackgroundTasks, status

from spinx_backend.api.deps import RuntimeDep
from spinx_backend.contracts.agent import RunKind
from spinx_backend.contracts.system import PROTOCOL_VERSION, Capabilities, Health, HealthStatus

router = APIRouter(prefix="/v1", tags=["system"])
LLM_PROVIDERS = ("anthropic", "local")


@router.get("/health", response_model=Health)
async def health(runtime: RuntimeDep) -> Health:
    return Health(
        status=HealthStatus.OK,
        version=runtime.version,
        protocol=PROTOCOL_VERSION,
        uptime_s=runtime.uptime_s,
        capabilities=Capabilities(
            # the configured provider first; the other one can be chosen per agent profile
            llm_providers=sorted(LLM_PROVIDERS, key=lambda p: p != runtime.settings.llm.provider),
            embedding_providers=[e.model_id] if (e := runtime.embeddings()) else [],
            market_providers=[runtime.provider().name],
            run_kinds=[kind.value for kind in RunKind],
        ),
    )


@router.post("/shutdown", status_code=status.HTTP_202_ACCEPTED)
async def shutdown(runtime: RuntimeDep, background: BackgroundTasks) -> dict[str, str]:
    # Respond first, then stop the server.
    background.add_task(runtime.request_shutdown, "api_shutdown")
    return {"status": "shutting_down"}
