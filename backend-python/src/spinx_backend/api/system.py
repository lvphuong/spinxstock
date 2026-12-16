"""Health and shutdown endpoints used by the Rust supervisor."""

from __future__ import annotations

from fastapi import APIRouter, BackgroundTasks, status

from spinx_backend.api.deps import RuntimeDep
from spinx_backend.contracts.agent import RunKind
from spinx_backend.contracts.system import PROTOCOL_VERSION, Capabilities, Health, HealthStatus

router = APIRouter(prefix="/v1", tags=["system"])


@router.get("/health", response_model=Health)
async def health(runtime: RuntimeDep) -> Health:
    return Health(
        status=HealthStatus.OK,
        version=runtime.version,
        protocol=PROTOCOL_VERSION,
        uptime_s=runtime.uptime_s,
        capabilities=Capabilities(
            # Phase 1 ships interfaces only; implementations arrive in Phases 2-3.
            llm_providers=[],
            embedding_providers=[],
            market_providers=[],
            run_kinds=[RunKind.DEMO.value],
        ),
    )


@router.post("/shutdown", status_code=status.HTTP_202_ACCEPTED)
async def shutdown(runtime: RuntimeDep, background: BackgroundTasks) -> dict[str, str]:
    # Respond first, then stop the server.
    background.add_task(runtime.request_shutdown, "api_shutdown")
    return {"status": "shutting_down"}
