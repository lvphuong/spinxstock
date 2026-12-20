"""Market data members fetched with their own provider key: end-of-day prices, foreign trading,
company profiles (docs/team-server.md §3.3).

Everyone signed in may read; members and admins may upload. Only final sessions are kept (after
15:30 Vietnam time, :func:`spinx_contracts.market.last_final_session`). A session is final data:
per (ticker, provider, date) the first upload wins, and a later one with other values is written
to ``market_conflicts`` for the admin (``spinx-admin market-conflicts``) instead of replacing it.
A profile changes over time, so the most recently fetched one wins.

``SPINX_SERVER_SHARE_MARKET_DATA=false`` switches all of this off: reads and uploads get 403.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi import Path as PathParam
from sqlalchemy import Table, select, tuple_
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from spinx_contracts.common import ApiSource, ErrorCode, Ticker
from spinx_contracts.market import (
    CompanyProfile,
    ForeignTradingDay,
    PriceBarEOD,
    last_final_session,
)
from spinx_contracts.team import (
    MAX_MARKET_DAYS,
    ForeignDownload,
    ForeignUpload,
    MarketBarsDownload,
    MarketBarsUpload,
    MarketUploadResult,
    ProfileDownload,
    ProfileUpload,
    PutResult,
    TeamRole,
)
from spinx_server.audit import audit
from spinx_server.db import company_profiles, foreign_trading, market_conflicts, price_bars
from spinx_server.deps import EngineDep, Session, SessionDep, SettingsDep, check_protocol, client_ip
from spinx_server.deps import require_role as _require_role
from spinx_server.errors import ApiError

router = APIRouter(dependencies=[Depends(check_protocol)])

TickerPath = Annotated[Ticker, PathParam()]
Uploader = Annotated[Session, Depends(_require_role(TeamRole.ADMIN, TeamRole.MEMBER))]
Provider = Annotated[str, Query(min_length=1, max_length=50, pattern=r"^[a-z0-9_.-]+$")]
MARKET_OFF = "Máy chủ nhóm đã tắt chia sẻ dữ liệu thị trường."
#: Rows per INSERT: asyncpg allows 32767 parameters per statement.
BATCH = 500
#: How far ahead of the server's clock a profile's fetch time may be (clock skew).
CLOCK_SKEW = timedelta(minutes=5)

type Row = PriceBarEOD | ForeignTradingDay


def _require_sharing(settings: SettingsDep) -> None:
    if not settings.share_market_data:
        raise ApiError(403, ErrorCode.FORBIDDEN, MARKET_OFF)


Sharing = Depends(_require_sharing)


def _invalid(message: str, problems: Sequence[str] = ()) -> ApiError:
    return ApiError(
        422, ErrorCode.VALIDATION_ERROR, message, detail="; ".join(problems[:10]) or None
    )


def _window(start: date, end: date) -> None:
    if start > end:
        raise _invalid("Ngày bắt đầu sau ngày kết thúc.")
    if (end - start).days > MAX_MARKET_DAYS:
        raise _invalid(f"Khoảng thời gian tối đa {MAX_MARKET_DAYS} ngày.")


def source_provider(sources: Sequence[object]) -> str | None:
    """The provider a row came from: every source is an ``ApiSource`` of that one provider."""
    providers = {s.provider for s in sources if isinstance(s, ApiSource)}
    if len(providers) != 1 or not all(isinstance(s, ApiSource) for s in sources):
        return None
    return providers.pop()


def _plain(value: object) -> object:
    return format(value.normalize(), "f") if isinstance(value, Decimal) else value


def bar_values(bar: PriceBarEOD) -> tuple[object, ...]:
    """What makes two uploads of a session the same (the fetch time in the source does not)."""
    return tuple(
        _plain(v)
        for v in (
            bar.open,
            bar.high,
            bar.low,
            bar.close,
            bar.volume,
            bar.traded_value,
            bar.adjusted,
        )
    )


def foreign_values(day: ForeignTradingDay) -> tuple[object, ...]:
    return tuple(
        _plain(v)
        for v in (
            day.buy_volume,
            day.sell_volume,
            day.buy_value,
            day.sell_value,
            day.net_volume,
            day.net_value,
            day.room_remaining,
        )
    )


@dataclass(frozen=True)
class Dataset:
    name: str  # eod | foreign, as market_conflicts.dataset
    table: Table
    model: type[PriceBarEOD] | type[ForeignTradingDay]
    values: Callable[[Any], tuple[object, ...]]
    columns: Callable[[Any], dict[str, object]]


EOD = Dataset(
    "eod",
    price_bars,
    PriceBarEOD,
    bar_values,
    lambda b: {
        "open": b.open,
        "high": b.high,
        "low": b.low,
        "close": b.close,
        "volume": b.volume,
    },
)
FOREIGN = Dataset(
    "foreign",
    foreign_trading,
    ForeignTradingDay,
    foreign_values,
    lambda d: {
        "buy_volume": d.buy_volume,
        "sell_volume": d.sell_volume,
        "net_volume": d.net_volume,
        "net_value": d.net_value,
    },
)


async def _read(
    engine: EngineDep, dataset: Dataset, ticker: str, provider: str, start: date, end: date
) -> list[Any]:
    _window(start, end)
    table = dataset.table
    async with engine.connect() as conn:
        rows = await conn.execute(
            select(table.c.row)
            .where(
                table.c.ticker == ticker,
                table.c.provider == provider,
                table.c.date.between(start, end),
            )
            .order_by(table.c.date)
        )
        return [dataset.model.model_validate(r.row) for r in rows]


def _check(ticker: str, items: Sequence[Row]) -> list[tuple[str, Row]]:
    """``(provider, row)`` for every row, or 422 with what is wrong."""
    problems: list[str] = []
    out: list[tuple[str, Row]] = []
    seen: set[tuple[str, date]] = set()
    for item in items:
        provider = source_provider(item.sources)
        if item.ticker != ticker:
            problems.append(f"{item.date}: mã {item.ticker} khác {ticker}")
        if provider is None:
            problems.append(f"{item.date}: cần đúng một nhà cung cấp (ApiSource) làm nguồn")
            continue
        if (provider, item.date) in seen:
            problems.append(f"{item.date}: trùng ngày")
        seen.add((provider, item.date))
        out.append((provider, item))
    if problems:
        raise _invalid("Dữ liệu thị trường không hợp lệ.", problems)
    return out


def _digest(values: tuple[object, ...]) -> str:
    return hashlib.sha256(json.dumps(values, default=str).encode()).hexdigest()


async def _store(
    conn: AsyncConnection,
    dataset: Dataset,
    ticker: str,
    rows: list[tuple[str, Row]],
    session: Session,
) -> tuple[int, int, int]:
    """Insert new sessions; compare the rest with what is stored. ``(accepted, unchanged,
    conflicts)``."""
    table = dataset.table
    accepted = unchanged = conflicts = 0
    for start in range(0, len(rows), BATCH):
        batch = rows[start : start + BATCH]
        inserted = {
            (r.provider, r.date)
            for r in await conn.execute(
                pg_insert(table)
                .values(
                    [
                        {
                            "ticker": ticker,
                            "provider": provider,
                            "date": item.date,
                            **dataset.columns(item),
                            "row": item.model_dump(mode="json"),
                            "contributed_by": session.user_id,
                        }
                        for provider, item in batch
                    ]
                )
                .on_conflict_do_nothing(
                    index_elements=[table.c.ticker, table.c.provider, table.c.date]
                )
                .returning(table.c.provider, table.c.date)
            )
        }
        accepted += len(inserted)
        rest = [(p, item) for p, item in batch if (p, item.date) not in inserted]
        if not rest:
            continue
        stored = {
            (r.provider, r.date): dataset.model.model_validate(r.row)
            for r in await conn.execute(
                select(table.c.provider, table.c.date, table.c.row).where(
                    table.c.ticker == ticker,
                    tuple_(table.c.provider, table.c.date).in_(
                        [(p, item.date) for p, item in rest]
                    ),
                )
            )
        }
        differing = []
        for provider, item in rest:
            existing = stored[(provider, item.date)]
            incoming = dataset.values(item)
            if dataset.values(existing) == incoming:
                unchanged += 1
                continue
            conflicts += 1
            differing.append(
                {
                    "dataset": dataset.name,
                    "ticker": ticker,
                    "provider": provider,
                    "date": item.date,
                    "existing": existing.model_dump(mode="json"),
                    "incoming": item.model_dump(mode="json"),
                    "incoming_sha256": _digest(incoming),
                    "contributed_by": session.user_id,
                }
            )
        if differing:
            await conn.execute(
                pg_insert(market_conflicts)
                .values(differing)
                .on_conflict_do_nothing(constraint="uq_market_conflicts_value")
            )
    return accepted, unchanged, conflicts


async def _upload(
    engine: EngineDep,
    dataset: Dataset,
    ticker: str,
    items: Sequence[Row],
    session: Session,
    request: Request,
) -> MarketUploadResult:
    checked = _check(ticker, items)
    final = last_final_session(datetime.now(UTC))
    rows = [(p, item) for p, item in checked if item.date <= final]
    skipped = len(checked) - len(rows)
    async with engine.begin() as conn:
        accepted, unchanged, conflicts = await _store(conn, dataset, ticker, rows, session)
        if accepted or conflicts:
            await audit(
                conn,
                f"market.{dataset.name}",
                actor=session.username,
                user_id=session.user_id,
                object_type="ticker",
                object_id=ticker,
                ip=client_ip(request),
                detail={"accepted": accepted, "conflicts": conflicts, "unchanged": unchanged},
            )
    return MarketUploadResult(
        accepted=accepted, unchanged=unchanged, conflicts=conflicts, skipped=skipped
    )


# ------------------------------------------------------------------------------------ prices


@router.get("/market/{ticker}/eod", dependencies=[Sharing])
async def get_eod(
    ticker: TickerPath,
    provider: Provider,
    start: Annotated[date, Query()],
    end: Annotated[date, Query()],
    _session: SessionDep,
    engine: EngineDep,
) -> MarketBarsDownload:
    return MarketBarsDownload(bars=await _read(engine, EOD, ticker, provider, start, end))


@router.post("/market/{ticker}/eod", dependencies=[Sharing])
async def post_eod(
    ticker: TickerPath,
    body: MarketBarsUpload,
    session: Uploader,
    engine: EngineDep,
    request: Request,
) -> MarketUploadResult:
    return await _upload(engine, EOD, ticker, body.bars, session, request)


# ------------------------------------------------------------------------------------ foreign


@router.get("/market/{ticker}/foreign", dependencies=[Sharing])
async def get_foreign(
    ticker: TickerPath,
    provider: Provider,
    start: Annotated[date, Query()],
    end: Annotated[date, Query()],
    _session: SessionDep,
    engine: EngineDep,
) -> ForeignDownload:
    return ForeignDownload(days=await _read(engine, FOREIGN, ticker, provider, start, end))


@router.post("/market/{ticker}/foreign", dependencies=[Sharing])
async def post_foreign(
    ticker: TickerPath,
    body: ForeignUpload,
    session: Uploader,
    engine: EngineDep,
    request: Request,
) -> MarketUploadResult:
    return await _upload(engine, FOREIGN, ticker, body.days, session, request)


# ------------------------------------------------------------------------------------ profile


@router.get("/market/{ticker}/profile", dependencies=[Sharing])
async def get_profile(
    ticker: TickerPath, _session: SessionDep, engine: EngineDep
) -> ProfileDownload:
    async with engine.connect() as conn:
        row = (
            await conn.execute(
                select(company_profiles.c.profile, company_profiles.c.fetched_at).where(
                    company_profiles.c.ticker == ticker
                )
            )
        ).first()
    if row is None:
        raise ApiError(404, ErrorCode.NOT_FOUND, "Máy chủ nhóm chưa có hồ sơ của mã này.")
    return ProfileDownload(
        profile=CompanyProfile.model_validate(row.profile), fetched_at=row.fetched_at
    )


@router.put("/market/{ticker}/profile", dependencies=[Sharing])
async def put_profile(
    ticker: TickerPath,
    body: ProfileUpload,
    session: Uploader,
    engine: EngineDep,
    request: Request,
    response: Response,
) -> PutResult:
    profile, fetched_at = body.profile, body.fetched_at
    if profile.ticker != ticker:
        raise _invalid(f"Hồ sơ của mã {profile.ticker}, không phải {ticker}.")
    if source_provider(profile.sources) is None:
        raise _invalid("Hồ sơ cần đúng một nhà cung cấp (ApiSource) làm nguồn.")
    if fetched_at.tzinfo is None:
        raise _invalid("fetched_at cần có múi giờ.")
    if fetched_at > datetime.now(UTC) + CLOCK_SKEW:
        raise _invalid("fetched_at ở tương lai.")
    insert = pg_insert(company_profiles).values(
        ticker=ticker,
        profile=profile.model_dump(mode="json"),
        fetched_at=fetched_at,
        contributed_by=session.user_id,
    )
    async with engine.begin() as conn:
        stored = (
            await conn.execute(
                insert.on_conflict_do_update(
                    index_elements=[company_profiles.c.ticker],
                    set_={
                        "profile": insert.excluded.profile,
                        "fetched_at": insert.excluded.fetched_at,
                        "contributed_by": insert.excluded.contributed_by,
                        "uploaded_at": insert.excluded.uploaded_at,
                    },
                    where=company_profiles.c.fetched_at < insert.excluded.fetched_at,
                ).returning(company_profiles.c.ticker)
            )
        ).first()
        if stored is None:
            return PutResult(created=False, detail="Máy chủ đã có hồ sơ lấy gần đây hơn.")
        await audit(
            conn,
            "market.profile",
            actor=session.username,
            user_id=session.user_id,
            object_type="ticker",
            object_id=ticker,
            ip=client_ip(request),
            detail={"fetched_at": fetched_at.isoformat()},
        )
    response.status_code = 201
    return PutResult(created=True)
