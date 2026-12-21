"""``spinx-admin``: database migrations, accounts, device tokens, the shared market data and the
vector indexes. There is no web admin page.

On the VPS: ``docker compose exec api spinx-admin <command>``. ``migrate`` and building a vector
index need the owner of the tables: ``docker compose run --rm migrate spinx-admin <command>``.
Passwords are typed at a prompt or piped with ``--password-stdin``; they are never command-line
arguments (those end up in the shell history and the process list).
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import hashlib
import re
import sys
import unicodedata
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, TextIO

from pydantic import ValidationError
from sqlalchemy import delete, func, insert, select, text, update
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from spinx_contracts.team import TeamRole
from spinx_server.app import MIN_PGVECTOR
from spinx_server.audit import CLI_ACTOR, audit
from spinx_server.blobstore import LocalFsBlobStore
from spinx_server.config import ServerSettings
from spinx_server.db import (
    chunk_sets,
    chunk_vectors,
    company_profiles,
    device_tokens,
    documents,
    fact_sets,
    foreign_trading,
    login_attempts,
    make_engine,
    market_conflicts,
    price_bars,
    reports,
    users,
    vector_sets,
)
from spinx_server.migrate import current_revision, head_revision, upgrade
from spinx_server.security import hash_password, password_problem

USERNAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
#: Characters an embedding model id may have to get an index (it is written into the DDL).
MODEL_ID_RE = re.compile(r"^[A-Za-z0-9:/@._+-]{1,200}$")
HNSW_MAX_DIM = 2_000  # pgvector's HNSW limit for the vector type


class CliError(Exception):
    """A message for the operator; the command exits with status 1."""


@dataclass
class Context:
    args: argparse.Namespace
    database_url: str
    stdin: TextIO
    out: TextIO
    blob_dir: Path = Path("/data/blobs")

    def say(self, message: str) -> None:
        print(printable(message), file=self.out)


def printable(text: str) -> str:
    """``text`` without control characters (other than newlines and tabs): device names, model
    ids and file names come from members, and an escape sequence must not reach the terminal."""
    return "".join(ch if ch in "\n\t" or unicodedata.category(ch)[0] != "C" else "?" for ch in text)


def _read_password(ctx: Context) -> str:
    if ctx.args.password_stdin:
        password = ctx.stdin.readline().rstrip("\r\n")
    else:
        password = getpass.getpass("Mật khẩu mới: ")
        if getpass.getpass("Nhập lại: ") != password:
            raise CliError("Hai lần nhập không khớp.")
    problem = password_problem(password)
    if problem:
        raise CliError(problem)
    return password


def _username(value: str) -> str:
    if not USERNAME_RE.fullmatch(value):
        raise CliError("Tên đăng nhập chỉ gồm chữ không dấu, số, '.', '_' hoặc '-' (tối đa 64).")
    return value


async def _user_id(conn: AsyncConnection, username: str) -> uuid.UUID:
    found = (await conn.execute(select(users.c.id).where(users.c.username == username))).scalar()
    if found is None:
        raise CliError(f"Không có tài khoản '{username}'.")
    user_id: uuid.UUID = found
    return user_id


async def _revoke_all(conn: AsyncConnection, user_id: uuid.UUID) -> int:
    result = await conn.execute(
        update(device_tokens)
        .where(device_tokens.c.user_id == user_id, device_tokens.c.revoked_at.is_(None))
        .values(revoked_at=func.now())
    )
    return result.rowcount


def _table(ctx: Context, header: Sequence[str], rows: Sequence[Sequence[Any]]) -> None:
    cells = [[str(c) if c is not None else "-" for c in row] for row in [header, *rows]]
    widths = [max(len(row[i]) for row in cells) for i in range(len(header))]
    for row in cells:
        ctx.say("  ".join(c.ljust(w) for c, w in zip(row, widths, strict=True)).rstrip())


def _when(value: datetime | None) -> str | None:
    return value.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC") if value else None


# ----------------------------------------------------------------------------------- commands


async def cmd_check(ctx: Context, engine: AsyncEngine) -> int:
    async with engine.connect() as conn:
        revision = await current_revision(conn)
        vector = (
            await conn.execute(text("SELECT extversion FROM pg_extension WHERE extname = 'vector'"))
        ).scalar()
        superuser = (
            await conn.execute(text("SELECT rolsuper FROM pg_roles WHERE rolname = current_user"))
        ).scalar()
        role = (await conn.execute(text("SELECT current_user"))).scalar()
    head = head_revision()
    parsed = tuple(int(p) for p in str(vector).split(".")[:3]) if vector else None
    problems = []
    if revision != head:
        problems.append(f"schema ở {revision}, cần {head}: chạy 'spinx-admin migrate'")
    if parsed is None or parsed < MIN_PGVECTOR:
        problems.append(f"pgvector {vector}: cần 0.8.2 trở lên")
    ctx.say(f"schema:   {revision} (mới nhất {head})")
    ctx.say(f"pgvector: {vector}")
    ctx.say(f"role:     {role}{' (superuser!)' if superuser else ''}")
    for problem in problems:
        ctx.say(f"LỖI: {problem}")
    return 1 if problems else 0


async def cmd_create_user(ctx: Context, engine: AsyncEngine) -> int:
    username = _username(ctx.args.username)
    password = _read_password(ctx)
    password_hash = await asyncio.to_thread(hash_password, password)
    async with engine.begin() as conn:
        exists = (
            await conn.execute(select(users.c.id).where(users.c.username == username))
        ).first()
        if exists:
            raise CliError(f"Đã có tài khoản '{username}'.")
        user_id = (
            await conn.execute(
                insert(users)
                .values(
                    username=username,
                    display_name=ctx.args.display_name,
                    password_hash=password_hash,
                    role=ctx.args.role,
                )
                .returning(users.c.id)
            )
        ).scalar_one()
        await audit(
            conn,
            "user.create",
            actor=CLI_ACTOR,
            object_type="user",
            object_id=str(user_id),
            detail={"username": username, "role": ctx.args.role},
        )
    ctx.say(f"Đã tạo tài khoản '{username}' ({ctx.args.role}).")
    return 0


async def cmd_set_password(ctx: Context, engine: AsyncEngine) -> int:
    password = _read_password(ctx)
    password_hash = await asyncio.to_thread(hash_password, password)
    async with engine.begin() as conn:
        user_id = await _user_id(conn, ctx.args.username)
        await conn.execute(
            update(users)
            .where(users.c.id == user_id)
            .values(password_hash=password_hash, password_changed_at=func.now())
        )
        revoked = 0 if ctx.args.keep_tokens else await _revoke_all(conn, user_id)
        await audit(
            conn,
            "user.set_password",
            actor=CLI_ACTOR,
            object_type="user",
            object_id=str(user_id),
            detail={"tokens_revoked": revoked},
        )
    ctx.say(f"Đã đổi mật khẩu '{ctx.args.username}', thu hồi {revoked} phiên đăng nhập.")
    return 0


async def cmd_set_role(ctx: Context, engine: AsyncEngine) -> int:
    async with engine.begin() as conn:
        user_id = await _user_id(conn, ctx.args.username)
        await conn.execute(update(users).where(users.c.id == user_id).values(role=ctx.args.role))
        await audit(
            conn,
            "user.set_role",
            actor=CLI_ACTOR,
            object_type="user",
            object_id=str(user_id),
            detail={"role": ctx.args.role},
        )
    ctx.say(f"'{ctx.args.username}' giờ là {ctx.args.role}.")
    return 0


async def cmd_disable_user(ctx: Context, engine: AsyncEngine) -> int:
    async with engine.begin() as conn:
        user_id = await _user_id(conn, ctx.args.username)
        await conn.execute(
            update(users)
            .where(users.c.id == user_id, users.c.disabled_at.is_(None))
            .values(disabled_at=func.now())
        )
        revoked = await _revoke_all(conn, user_id)
        await audit(
            conn,
            "user.disable",
            actor=CLI_ACTOR,
            object_type="user",
            object_id=str(user_id),
            detail={"tokens_revoked": revoked},
        )
    ctx.say(f"Đã khoá '{ctx.args.username}', thu hồi {revoked} phiên đăng nhập.")
    return 0


async def cmd_enable_user(ctx: Context, engine: AsyncEngine) -> int:
    async with engine.begin() as conn:
        user_id = await _user_id(conn, ctx.args.username)
        await conn.execute(update(users).where(users.c.id == user_id).values(disabled_at=None))
        await audit(
            conn, "user.enable", actor=CLI_ACTOR, object_type="user", object_id=str(user_id)
        )
    ctx.say(f"Đã mở khoá '{ctx.args.username}'.")
    return 0


async def cmd_unlock_user(ctx: Context, engine: AsyncEngine) -> int:
    """Forget failed sign-ins, so a user locked out by guesses can sign in again at once."""
    async with engine.begin() as conn:
        removed = await conn.execute(
            delete(login_attempts).where(
                login_attempts.c.username == ctx.args.username, login_attempts.c.ok.is_(False)
            )
        )
        await audit(
            conn,
            "user.unlock",
            actor=CLI_ACTOR,
            object_type="user",
            object_id=ctx.args.username,
            detail={"failures_cleared": removed.rowcount},
        )
    ctx.say(f"Đã xoá {removed.rowcount} lần đăng nhập sai của '{ctx.args.username}'.")
    return 0


async def cmd_list_users(ctx: Context, engine: AsyncEngine) -> int:
    active_tokens = (
        select(func.count())
        .where(
            device_tokens.c.user_id == users.c.id,
            device_tokens.c.revoked_at.is_(None),
            device_tokens.c.expires_at > func.now(),
        )
        .scalar_subquery()
    )
    async with engine.connect() as conn:
        rows = (
            await conn.execute(
                select(
                    users.c.username,
                    users.c.display_name,
                    users.c.role,
                    users.c.disabled_at,
                    active_tokens.label("tokens"),
                ).order_by(users.c.username)
            )
        ).all()
    _table(
        ctx,
        ("TÊN", "HIỂN THỊ", "ROLE", "TRẠNG THÁI", "PHIÊN"),
        [
            (r.username, r.display_name, r.role, "khoá" if r.disabled_at else "hoạt động", r.tokens)
            for r in rows
        ],
    )
    return 0


async def cmd_list_tokens(ctx: Context, engine: AsyncEngine) -> int:
    query = (
        select(
            device_tokens.c.id,
            users.c.username,
            device_tokens.c.device_name,
            device_tokens.c.last_used_at,
            device_tokens.c.expires_at,
            device_tokens.c.revoked_at,
        )
        .join(users, users.c.id == device_tokens.c.user_id)
        .order_by(device_tokens.c.last_used_at.desc())
    )
    if ctx.args.username:
        query = query.where(users.c.username == ctx.args.username)
    if not ctx.args.all:
        query = query.where(
            device_tokens.c.revoked_at.is_(None), device_tokens.c.expires_at > func.now()
        )
    async with engine.connect() as conn:
        rows = (await conn.execute(query)).all()
    _table(
        ctx,
        ("ID", "TÊN", "MÁY", "DÙNG LẦN CUỐI", "HẾT HẠN", "THU HỒI"),
        [
            (
                r.id,
                r.username,
                r.device_name,
                _when(r.last_used_at),
                _when(r.expires_at),
                _when(r.revoked_at),
            )
            for r in rows
        ],
    )
    return 0


async def cmd_revoke_token(ctx: Context, engine: AsyncEngine) -> int:
    try:
        token_id = uuid.UUID(ctx.args.token_id)
    except ValueError as exc:
        raise CliError("ID phiên không hợp lệ (xem 'spinx-admin list-tokens').") from exc
    async with engine.begin() as conn:
        result = await conn.execute(
            update(device_tokens)
            .where(device_tokens.c.id == token_id, device_tokens.c.revoked_at.is_(None))
            .values(revoked_at=func.now())
        )
        if result.rowcount == 0:
            raise CliError("Không có phiên đang hoạt động với ID này.")
        await audit(
            conn,
            "token.revoke",
            actor=CLI_ACTOR,
            object_type="device_token",
            object_id=str(token_id),
        )
    ctx.say("Đã thu hồi phiên đăng nhập.")
    return 0


async def cmd_revoke_tokens(ctx: Context, engine: AsyncEngine) -> int:
    async with engine.begin() as conn:
        user_id = await _user_id(conn, ctx.args.username)
        revoked = await _revoke_all(conn, user_id)
        await audit(
            conn,
            "token.revoke_all",
            actor=CLI_ACTOR,
            object_type="user",
            object_id=str(user_id),
            detail={"tokens_revoked": revoked},
        )
    ctx.say(f"Đã thu hồi {revoked} phiên đăng nhập của '{ctx.args.username}'.")
    return 0


async def cmd_stats(ctx: Context, engine: AsyncEngine) -> int:
    day_ago = datetime.now(UTC) - timedelta(days=1)
    async with engine.connect() as conn:

        async def count(query: Any) -> int:
            return int((await conn.execute(query)).scalar_one())

        n_users = await count(select(func.count()).select_from(users))
        n_disabled = await count(select(func.count()).where(users.c.disabled_at.is_not(None)))
        n_tokens = await count(
            select(func.count()).where(
                device_tokens.c.revoked_at.is_(None), device_tokens.c.expires_at > func.now()
            )
        )
        n_ok = await count(
            select(func.count()).where(login_attempts.c.ok, login_attempts.c.at > day_ago)
        )
        n_failed = await count(
            select(func.count()).where(
                login_attempts.c.ok.is_(False), login_attempts.c.at > day_ago
            )
        )
        n_docs = await count(select(func.count()).where(documents.c.withdrawn_at.is_(None)))
        n_files = await count(select(func.count()).where(documents.c.file_uploaded_at.is_not(None)))
        n_fact_sets = await count(select(func.count()).select_from(fact_sets))
        n_chunk_sets = await count(select(func.count()).select_from(chunk_sets))
        n_bars = await count(select(func.count()).select_from(price_bars))
        n_foreign = await count(select(func.count()).select_from(foreign_trading))
        n_profiles = await count(select(func.count()).select_from(company_profiles))
        n_conflicts = await count(select(func.count()).select_from(market_conflicts))
        n_reports = await count(select(func.count()).where(reports.c.withdrawn_at.is_(None)))
        n_withdrawn = await count(select(func.count()).where(reports.c.withdrawn_at.is_not(None)))
        vectors = await _vector_models(conn)
    ctx.say(f"tài khoản:           {n_users} ({n_disabled} bị khoá)")
    ctx.say(f"phiên đang hoạt động: {n_tokens}")
    ctx.say(f"đăng nhập 24 giờ:    {n_ok} thành công, {n_failed} sai")
    ctx.say(f"tài liệu:            {n_docs} ({n_files} có file gốc)")
    ctx.say(f"bộ số liệu / chỉ mục: {n_fact_sets} / {n_chunk_sets}")
    ctx.say(f"phiên giá / khối ngoại / hồ sơ: {n_bars} / {n_foreign} / {n_profiles}")
    ctx.say(f"xung đột dữ liệu thị trường: {n_conflicts}")
    ctx.say(f"báo cáo nhóm:        {n_reports} ({n_withdrawn} đã rút)")
    by_model = ", ".join(f"{m} ({n})" for m, (_, n) in vectors.items()) or "chưa có"
    ctx.say(f"vector theo model:   {by_model}")
    return 0


async def cmd_verify_blobs(ctx: Context, engine: AsyncEngine) -> int:
    """Every document marked as having its file: is the blob there, and (unless --quick) does it
    still hash to its name?"""
    store = LocalFsBlobStore(ctx.blob_dir)
    async with engine.connect() as conn:
        shas = list(
            (
                await conn.execute(
                    select(documents.c.sha256)
                    .where(documents.c.file_uploaded_at.is_not(None))
                    .order_by(documents.c.sha256)
                )
            ).scalars()
        )
    bad: list[str] = []
    for sha in shas:
        if ctx.args.quick:
            ok = store.path(sha) is not None
        else:
            ok = await asyncio.to_thread(store.verify, sha)
        if not ok:
            bad.append(sha)
            ctx.say(f"hỏng hoặc thiếu: {sha}")
    ctx.say(f"Đã kiểm {len(shas)} file, {len(bad)} lỗi.")
    if bad:
        raise CliError(f"{len(bad)} file gốc bị thiếu hoặc không khớp mã băm")
    return 0


def _differences(existing: dict[str, Any], incoming: dict[str, Any]) -> str:
    """``close 25000→25100, volume 100→120``: the values two uploads of a session disagree on."""
    keys = [k for k in existing if k not in ("sources", "ticker", "date")]
    parts = [
        f"{k} {existing.get(k)}→{incoming.get(k)}"
        for k in keys
        if existing.get(k) != incoming.get(k)
    ]
    return ", ".join(parts) or "(chỉ khác nguồn)"


async def cmd_market_conflicts(ctx: Context, engine: AsyncEngine) -> int:
    """Sessions a member uploaded with other values than the stored (first) ones."""
    query = (
        select(market_conflicts, users.c.username)
        .select_from(
            market_conflicts.outerjoin(users, users.c.id == market_conflicts.c.contributed_by)
        )
        .order_by(market_conflicts.c.at.desc(), market_conflicts.c.id.desc())
        .limit(ctx.args.limit)
    )
    if ctx.args.ticker:
        query = query.where(market_conflicts.c.ticker == ctx.args.ticker.upper())
    async with engine.connect() as conn:
        rows = list(await conn.execute(query))
    _table(
        ctx,
        ["lúc", "dữ liệu", "mã", "ngày", "nguồn", "người gửi", "khác (đang lưu→gửi lên)"],
        [
            [
                _when(r.at),
                r.dataset,
                r.ticker,
                r.date.isoformat(),
                r.provider,
                r.username,
                _differences(r.existing, r.incoming),
            ]
            for r in rows
        ],
    )
    if not rows:
        ctx.say("Không có xung đột.")
    return 0


MARKET_DATASETS = {"eod": price_bars, "foreign": foreign_trading, "profile": company_profiles}


async def cmd_market_purge(ctx: Context, engine: AsyncEngine) -> int:
    """Delete a ticker's shared market data (e.g. after the provider corrected or adjusted its
    history), so the next member who fetches it from the provider seeds it again."""
    ticker = ctx.args.ticker.upper()
    names = list(MARKET_DATASETS) if ctx.args.dataset == "all" else [ctx.args.dataset]
    async with engine.begin() as conn:
        counts: dict[str, int] = {}
        for name in names:
            table = MARKET_DATASETS[name]
            if ctx.args.yes:
                counts[name] = (
                    await conn.execute(delete(table).where(table.c.ticker == ticker))
                ).rowcount
            else:
                counts[name] = int(
                    (
                        await conn.execute(select(func.count()).where(table.c.ticker == ticker))
                    ).scalar_one()
                )
        summary = ", ".join(f"{name}: {n}" for name, n in counts.items())
        if not ctx.args.yes:
            ctx.say(f"Sẽ xoá dữ liệu {ticker} ({summary}). Chạy lại với --yes để xoá.")
            return 0
        conflict_sets = [n for n in names if n != "profile"]
        if conflict_sets:
            await conn.execute(
                delete(market_conflicts).where(
                    market_conflicts.c.ticker == ticker,
                    market_conflicts.c.dataset.in_(conflict_sets),
                )
            )
        await audit(
            conn,
            "market.purge",
            actor=CLI_ACTOR,
            object_type="ticker",
            object_id=ticker,
            detail=counts,
        )
    ctx.say(f"Đã xoá dữ liệu thị trường của {ticker} ({summary}).")
    return 0


async def cmd_fact_set_drop(ctx: Context, engine: AsyncEngine) -> int:
    """Delete one fact set of a document (e.g. one with invented numbers): members then get the
    previous version again. Machines that already took it keep it until the document is removed
    and synced again there (docs/team-server-deploy.md, "Sự cố")."""
    sha = ctx.args.sha256.lower()
    if not re.fullmatch(r"[0-9a-f]{64}", sha):
        raise CliError("SHA256 phải gồm 64 ký tự hex.")
    async with engine.begin() as conn:
        row = (
            await conn.execute(
                select(fact_sets.c.id, fact_sets.c.fact_count, users.c.username)
                .select_from(fact_sets.outerjoin(users, users.c.id == fact_sets.c.uploaded_by))
                .where(
                    fact_sets.c.document_sha256 == sha,
                    fact_sets.c.extractor_version == ctx.args.version,
                )
            )
        ).first()
        if row is None:
            raise CliError(
                f"Tài liệu {sha[:12]}… không có bộ số liệu phiên bản {ctx.args.version}."
            )
        what = (
            f"bộ số liệu phiên bản {ctx.args.version} của {sha[:12]}… "
            f"({row.fact_count} chỉ tiêu, tải lên bởi {row.username or '-'})"
        )
        if not ctx.args.yes:
            ctx.say(f"Sẽ xoá {what}. Chạy lại với --yes để xoá.")
            return 0
        await conn.execute(delete(fact_sets).where(fact_sets.c.id == row.id))  # facts cascade
        await audit(
            conn,
            "fact_set.drop",
            actor=CLI_ACTOR,
            object_type="document",
            object_id=sha,
            detail={"extractor_version": ctx.args.version, "facts": row.fact_count},
        )
    ctx.say(f"Đã xoá {what}.")
    return 0


# ------------------------------------------------------------------------------------ parsing

Command = Callable[[Context, AsyncEngine], Awaitable[int]]
ROLES = [r.value for r in TeamRole]


def vector_index_name(model_id: str) -> str:
    return "ix_chunk_vectors_hnsw_" + hashlib.sha256(model_id.encode()).hexdigest()[:12]


async def _vector_models(conn: AsyncConnection) -> dict[str, tuple[list[int], int]]:
    """``model_id → (dimensions seen, vectors)``."""
    dims: dict[str, list[int]] = {}
    for row in await conn.execute(
        select(vector_sets.c.model_id, vector_sets.c.dim)
        .distinct()
        .order_by(vector_sets.c.model_id, vector_sets.c.dim)
    ):
        dims.setdefault(row.model_id, []).append(row.dim)
    counts = {
        row.model_id: int(row.n)
        for row in await conn.execute(
            select(chunk_vectors.c.model_id, func.count().label("n")).group_by(
                chunk_vectors.c.model_id
            )
        )
    }
    return {model: (found, counts.get(model, 0)) for model, found in dims.items()}


async def cmd_vector_index(ctx: Context, engine: AsyncEngine) -> int:
    """Without a model: the embedding models with vectors here, and which have an HNSW index.
    With one: build that model's index (or drop it). Search works without an index (it compares
    every vector of the model); an index makes it fast once there are many."""
    async with engine.connect() as conn:
        models = await _vector_models(conn)
        indexes = set(
            (
                await conn.execute(
                    text(
                        "SELECT indexname FROM pg_indexes WHERE tablename = 'chunk_vectors' "
                        "AND indexname LIKE 'ix\\_chunk\\_vectors\\_hnsw\\_%'"
                    )
                )
            ).scalars()
        )
    model_id: str | None = ctx.args.model_id
    if model_id is None:
        if not models:
            ctx.say("Chưa có vector nào.")
            return 0
        rows = [
            [
                model,
                "/".join(map(str, found)),
                str(n),
                "có" if vector_index_name(model) in indexes else "chưa",
            ]
            for model, (found, n) in models.items()
        ]
        _table(ctx, ["MODEL", "CHIỀU", "VECTOR", "CHỈ MỤC"], rows)
        return 0
    name = vector_index_name(model_id)
    if ctx.args.drop:
        statement = f"DROP INDEX CONCURRENTLY IF EXISTS {name}"
    else:
        if model_id not in models:
            raise CliError(f"Máy chủ chưa có vector của model '{model_id}'.")
        if not MODEL_ID_RE.fullmatch(model_id):
            raise CliError(f"Tên model '{model_id}' có ký tự không dùng được trong chỉ mục.")
        found, _ = models[model_id]
        if len(found) != 1:
            raise CliError(f"Model '{model_id}' có vector nhiều cỡ ({found}).")
        dim = found[0]
        if dim > HNSW_MAX_DIM:
            raise CliError(f"HNSW chỉ hỗ trợ tới {HNSW_MAX_DIM} chiều, model này {dim}.")
        statement = (
            f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {name} ON chunk_vectors "
            f"USING hnsw ((embedding::vector({dim})) vector_cosine_ops) "
            f"WHERE model_id = '{model_id}'"
        )
    try:
        async with engine.connect() as conn:
            autocommit = await conn.execution_options(isolation_level="AUTOCOMMIT")
            await autocommit.execute(text(statement))
    except ProgrammingError as exc:
        if "must be owner" in str(exc):
            raise CliError(
                "Cần quyền chủ bảng: docker compose run --rm migrate spinx-admin vector-index …"
            ) from exc
        raise
    async with engine.begin() as conn:
        await audit(
            conn,
            "vector_index.drop" if ctx.args.drop else "vector_index.create",
            actor=CLI_ACTOR,
            object_type="vector_model",
            object_id=model_id,
        )
    ctx.say(f"Đã {'xoá' if ctx.args.drop else 'tạo'} chỉ mục {name} cho {model_id}.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="spinx-admin", description="Quản trị máy chủ nhóm spinxstock."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def add(name: str, help_text: str, func: Command | None) -> argparse.ArgumentParser:
        command = sub.add_parser(name, help=help_text)
        command.set_defaults(func=func)
        return command

    add("migrate", "đưa schema lên bản mới nhất (dùng role owner)", None)
    add("check", "kiểm tra schema, pgvector, role kết nối", cmd_check)
    p = add("create-user", "tạo tài khoản", cmd_create_user)
    p.add_argument("username")
    p.add_argument("--role", choices=ROLES, default=TeamRole.MEMBER.value)
    p.add_argument("--display-name")
    p.add_argument("--password-stdin", action="store_true", help="đọc mật khẩu từ dòng đầu stdin")
    p = add("set-password", "đổi mật khẩu (mặc định thu hồi mọi phiên)", cmd_set_password)
    p.add_argument("username")
    p.add_argument("--password-stdin", action="store_true")
    p.add_argument("--keep-tokens", action="store_true", help="giữ các phiên đang đăng nhập")
    p = add("set-role", "đổi role", cmd_set_role)
    p.add_argument("username")
    p.add_argument("role", choices=ROLES)
    for name, help_text, handler in (
        ("disable-user", "khoá tài khoản và thu hồi mọi phiên", cmd_disable_user),
        ("enable-user", "mở khoá tài khoản", cmd_enable_user),
        ("unlock-user", "xoá các lần đăng nhập sai (gỡ khoá tạm)", cmd_unlock_user),
        ("revoke-tokens", "thu hồi mọi phiên của một tài khoản", cmd_revoke_tokens),
    ):
        add(name, help_text, handler).add_argument("username")
    add("list-users", "liệt kê tài khoản", cmd_list_users)
    p = add("list-tokens", "liệt kê phiên đăng nhập", cmd_list_tokens)
    p.add_argument("username", nargs="?")
    p.add_argument("--all", action="store_true", help="cả phiên đã thu hồi hoặc hết hạn")
    add("revoke-token", "thu hồi một phiên", cmd_revoke_token).add_argument("token_id")
    add("stats", "số liệu tổng quan", cmd_stats)
    p = add("verify-blobs", "kiểm tra file gốc của tài liệu (mã băm)", cmd_verify_blobs)
    p.add_argument("--quick", action="store_true", help="chỉ kiểm file có tồn tại")
    p = add(
        "market-conflicts",
        "các phiên giá/khối ngoại thành viên gửi lên khác bản đang lưu",
        cmd_market_conflicts,
    )
    p.add_argument("--ticker")
    p.add_argument("--limit", type=int, default=50)
    p = add("market-purge", "xoá dữ liệu thị trường của một mã trên máy chủ", cmd_market_purge)
    p.add_argument("ticker")
    p.add_argument("--dataset", choices=[*MARKET_DATASETS, "all"], default="all")
    p.add_argument("--yes", action="store_true", help="xoá thật (mặc định chỉ đếm)")
    p = add("fact-set-drop", "xoá một bộ số liệu của tài liệu (vd. số liệu bịa)", cmd_fact_set_drop)
    p.add_argument("sha256")
    p.add_argument("version", type=int)
    p.add_argument("--yes", action="store_true", help="xoá thật (mặc định chỉ cho xem)")
    p = add(
        "vector-index",
        "các model embedding có vector; tạo (hoặc --drop) chỉ mục HNSW của một model",
        cmd_vector_index,
    )
    p.add_argument("model_id", nargs="?")
    p.add_argument("--drop", action="store_true")
    return parser


async def _run(ctx: Context, func: Command) -> int:
    engine = make_engine(ctx.database_url)
    try:
        return await func(ctx, engine)
    finally:
        await engine.dispose()


def main(
    argv: Sequence[str] | None = None,
    *,
    stdin: TextIO | None = None,
    out: TextIO | None = None,
    err: TextIO | None = None,
) -> int:
    # messages are Vietnamese: a Windows console (cp1252) would fail on them
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    err = err or sys.stderr
    try:
        settings = ServerSettings()
    except ValidationError:
        print("Thiếu SPINX_SERVER_DATABASE_URL.", file=err)
        return 1
    ctx = Context(
        args,
        settings.database_url.get_secret_value(),
        stdin or sys.stdin,
        out or sys.stdout,
        blob_dir=settings.blob_dir,
    )
    try:
        if args.func is None:  # migrate: alembic runs its own event loop
            upgrade(ctx.database_url)
            ctx.say(f"Schema đã ở bản mới nhất ({head_revision()}).")
            return 0
        return asyncio.run(_run(ctx, args.func))
    except CliError as exc:
        print(printable(f"LỖI: {exc}"), file=err)
        return 1


if __name__ == "__main__":
    sys.exit(main())
