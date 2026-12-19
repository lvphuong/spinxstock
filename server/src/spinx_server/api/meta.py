"""``GET /api/v1/meta``: what a client checks before it signs in. Public, no protocol header."""

from __future__ import annotations

from fastapi import APIRouter

from spinx_contracts.team import TEAM_PROTOCOL, TeamFeatures, TeamLimits, TeamServerInfo
from spinx_server import __version__
from spinx_server.deps import SettingsDep

router = APIRouter()


@router.get("/meta")
async def meta(settings: SettingsDep) -> TeamServerInfo:
    return TeamServerInfo(
        name=settings.name,
        server_version=__version__,
        protocol=TEAM_PROTOCOL,
        min_client_version=settings.min_client_version,
        features=TeamFeatures(share_market_data=settings.share_market_data),
        limits=TeamLimits(
            max_file_mb=settings.max_file_mb,
            max_body_mb=settings.max_body_mb,
            max_bulk_mb=settings.max_bulk_mb,
        ),
    )
