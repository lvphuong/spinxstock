"""``GET /api/v1/meta``: what a client checks before it signs in. Public, no protocol header."""

from __future__ import annotations

from fastapi import APIRouter
from sqlalchemy import select

from spinx_contracts.team import TEAM_PROTOCOL, TeamFeatures, TeamLimits, TeamServerInfo
from spinx_server import __version__
from spinx_server.api.search import EmbedderDep
from spinx_server.db import vector_sets
from spinx_server.deps import EngineDep, SettingsDep

router = APIRouter()


@router.get("/meta")
async def meta(settings: SettingsDep, engine: EngineDep, embedder: EmbedderDep) -> TeamServerInfo:
    async with engine.connect() as conn:
        models = (
            await conn.execute(
                select(vector_sets.c.model_id).distinct().order_by(vector_sets.c.model_id)
            )
        ).scalars()
        vector_models = list(models)
    return TeamServerInfo(
        name=settings.name,
        server_version=__version__,
        protocol=TEAM_PROTOCOL,
        min_client_version=settings.min_client_version,
        features=TeamFeatures(
            share_market_data=settings.share_market_data,
            vector_models=vector_models,
            search=True,
            embedding_model=embedder.model_id if embedder else None,
        ),
        limits=TeamLimits(
            max_file_mb=settings.max_file_mb,
            max_body_mb=settings.max_body_mb,
            max_bulk_mb=settings.max_bulk_mb,
        ),
    )
