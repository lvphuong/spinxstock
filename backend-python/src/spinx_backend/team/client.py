"""HTTP client of the team server (``/api/v1``).

Every failure becomes a :class:`TeamError`. Callers on the app's normal paths catch
:class:`TeamUnavailableError` and carry on with local data. A circuit breaker keeps a server that
does not answer from costing a connect timeout on every call: after two failures in a row it
counts as offline for a minute.

Only ``https://`` servers are accepted, except ``http://`` on this machine (development and tests).
Certificates are always verified; ``HTTPS_PROXY`` and ``SSL_CERT_FILE`` apply as for every other
outgoing call of the sidecar.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import socket
import time
from collections.abc import AsyncIterator, Callable, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, TypeAdapter, ValidationError

from spinx_backend import __version__
from spinx_contracts.common import ErrorBody, ErrorCode
from spinx_contracts.documents import DocumentMeta
from spinx_contracts.market import ForeignTradingDay, PriceBarEOD
from spinx_contracts.team import (
    CLIENT_VERSION_HEADER,
    MAX_REPORT_LIST,
    PROTOCOL_HEADER,
    TEAM_PROTOCOL,
    ChunkSetDownload,
    ChunkSetUpload,
    DocumentCheckRequest,
    DocumentCheckResponse,
    DocumentUpload,
    FactSetDownload,
    FactSetUpload,
    ForeignDownload,
    ForeignUpload,
    LoginRequest,
    LoginResponse,
    MarketBarsDownload,
    MarketBarsUpload,
    MarketUploadResult,
    OcrPage,
    PageSetDownload,
    PageSetUpload,
    ProfileDownload,
    ProfileUpload,
    PutResult,
    ReportShare,
    TeamDocument,
    TeamReportDownload,
    TeamReportList,
    TeamReportSummary,
    TeamSearchRequest,
    TeamSearchResult,
    TeamServerInfo,
    TeamSession,
    VectorSetUpload,
)

LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
BREAKER_FAILURES = 2
BREAKER_OPEN_S = 60.0
FILE_TIMEOUT_S = 600.0
_STREAM_CHUNK = 1 << 20
_DOCUMENTS = TypeAdapter(list[TeamDocument])


class TeamError(Exception):
    """A call to the team server failed. ``message`` is for the user (Vietnamese)."""

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        code: ErrorCode | None = None,
        detail: str | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code
        self.detail = detail


class TeamUnavailableError(TeamError):
    """No answer: network error, timeout, a 5xx, or the breaker is open. Try again later."""


class TeamAuthError(TeamError):
    """The server refused the credentials or the token (revoked, expired, account disabled)."""


class TeamIncompatibleError(TeamError):
    """Another protocol, an app older than the server allows, or a reply this app cannot read."""


class TeamRejectedError(TeamError):
    """The server refused the request (4xx). Repeating it unchanged does not help, except
    :attr:`retryable` ones (rate limits)."""

    @property
    def retryable(self) -> bool:
        return self.status in (408, 425, 429)


def normalize_server_url(raw: str) -> str:
    """``https://host[:port][/path]`` without a trailing slash. Raises ValueError (Vietnamese)."""
    text = raw.strip().rstrip("/")
    try:
        parts = urlsplit(text)
        host = (parts.hostname or "").lower()
        port = parts.port
    except ValueError as exc:
        raise ValueError("Địa chỉ máy chủ nhóm không hợp lệ.") from exc
    if parts.scheme not in ("https", "http") or not host:
        raise ValueError("Địa chỉ máy chủ nhóm cần có dạng https://ten-mien.")
    if parts.scheme == "http" and host not in LOCAL_HOSTS:
        raise ValueError("Máy chủ nhóm phải dùng https:// (http:// chỉ dùng được trên máy này).")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise ValueError("Địa chỉ máy chủ nhóm không được chứa tài khoản, '?' hay '#'.")
    netloc = f"[{host}]" if ":" in host else host
    if port is not None:
        netloc += f":{port}"
    return f"{parts.scheme}://{netloc}{parts.path}"


def device_name() -> str:
    """Shown in the server's session list, so the user recognises this machine."""
    return (socket.gethostname() or "spinxstock").strip()[:100] or "spinxstock"


def version_tuple(text: str) -> tuple[int, ...] | None:
    try:
        return tuple(int(p) for p in text.strip().split("+")[0].split("-")[0].split("."))
    except ValueError:
        return None


def check_compatible(info: TeamServerInfo, app_version: str = __version__) -> None:
    if info.protocol != TEAM_PROTOCOL:
        raise TeamIncompatibleError(
            "Máy chủ nhóm dùng giao thức khác phiên bản spinxstock này.",
            detail=f"server protocol {info.protocol}, app {TEAM_PROTOCOL}",
        )
    minimum, current = version_tuple(info.min_client_version), version_tuple(app_version)
    if minimum is not None and current is not None and current < minimum:
        raise TeamIncompatibleError(
            f"Máy chủ nhóm cần spinxstock {info.min_client_version} trở lên. Hãy cập nhật app."
        )


class CircuitBreaker:
    def __init__(
        self,
        failures: int = BREAKER_FAILURES,
        open_s: float = BREAKER_OPEN_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._failures = failures
        self._open_s = open_s
        self._clock = clock
        self._count = 0
        self._open_until = 0.0

    @property
    def is_open(self) -> bool:
        return self._clock() < self._open_until

    def check(self) -> None:
        if self.is_open:
            raise TeamUnavailableError("Máy chủ nhóm đang không trả lời; sẽ thử lại sau.")

    def failure(self) -> None:
        # Once tripped, the count stays: after the pause a single further failure reopens it.
        self._count += 1
        if self._count >= self._failures:
            self._open_until = self._clock() + self._open_s

    def success(self) -> None:
        self._count = 0
        self._open_until = 0.0


async def _file_chunks(path: Path) -> AsyncIterator[bytes]:
    with path.open("rb") as handle:
        while chunk := handle.read(_STREAM_CHUNK):
            yield chunk


class TeamClient:
    def __init__(
        self,
        server_url: str,
        token: str | None,
        *,
        connect_timeout_s: float = 5.0,
        request_timeout_s: float = 20.0,
        transport: httpx.AsyncBaseTransport | None = None,
        breaker: CircuitBreaker | None = None,
    ) -> None:
        headers = {
            PROTOCOL_HEADER: str(TEAM_PROTOCOL),
            CLIENT_VERSION_HEADER: __version__,
            "User-Agent": f"spinxstock/{__version__}",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        self.server_url = server_url
        self.breaker = breaker or CircuitBreaker()
        self._connect_timeout_s = connect_timeout_s
        self._http = httpx.AsyncClient(
            base_url=server_url + "/api/v1",
            headers=headers,
            timeout=httpx.Timeout(request_timeout_s, connect=connect_timeout_s),
            transport=transport,
            follow_redirects=False,
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def __aenter__(self) -> TeamClient:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.aclose()

    # ------------------------------------------------------------------ plumbing

    def _file_timeout(self) -> httpx.Timeout:
        return httpx.Timeout(FILE_TIMEOUT_S, connect=self._connect_timeout_s)

    async def _send(self, request: httpx.Request, *, stream: bool = False) -> httpx.Response:
        self.breaker.check()
        try:
            response = await self._http.send(request, stream=stream)
        except httpx.HTTPError as exc:
            self.breaker.failure()
            raise TeamUnavailableError(
                "Không kết nối được máy chủ nhóm.", detail=f"{type(exc).__name__}: {exc}"
            ) from exc
        if response.status_code >= 500:
            self.breaker.failure()
            if stream:
                await response.aread()
            raise TeamUnavailableError(
                "Máy chủ nhóm đang gặp lỗi; sẽ thử lại sau.",
                status=response.status_code,
                detail=_error_text(response),
            )
        self.breaker.success()
        if response.status_code >= 400:
            if stream:
                await response.aread()
            raise _rejection(response)
        return response

    async def _call(
        self,
        method: str,
        path: str,
        *,
        json: Any = None,
        params: Mapping[str, str | int] | None = None,
    ) -> httpx.Response:
        return await self._send(self._http.build_request(method, path, json=json, params=params))

    async def _put_model(self, path: str, body: BaseModel) -> PutResult:
        response = await self._call("PUT", path, json=body.model_dump(mode="json"))
        return _parse(response, PutResult)

    async def _get_or_none[M: BaseModel](
        self, path: str, model: type[M], params: Mapping[str, str | int] | None = None
    ) -> M | None:
        try:
            response = await self._call("GET", path, params=params)
        except TeamRejectedError as exc:
            if exc.status == 404:
                return None
            raise
        return _parse(response, model)

    # ------------------------------------------------------------------ session

    async def meta(self) -> TeamServerInfo:
        return _parse(await self._call("GET", "/meta"), TeamServerInfo)

    async def login(self, body: LoginRequest) -> LoginResponse:
        payload = {
            "username": body.username,
            "password": body.password.get_secret_value(),
            "device_name": body.device_name,
        }
        return _parse(await self._call("POST", "/auth/login", json=payload), LoginResponse)

    async def logout(self) -> None:
        await self._call("POST", "/auth/logout")

    async def me(self) -> TeamSession:
        return _parse(await self._call("GET", "/me"), TeamSession)

    # ------------------------------------------------------------------ documents

    async def check_documents(self, sha256: list[str]) -> list[TeamDocument]:
        body = DocumentCheckRequest(sha256=sha256)
        response = await self._call("POST", "/documents/check", json=body.model_dump(mode="json"))
        return _parse(response, DocumentCheckResponse).documents

    async def ticker_documents(self, ticker: str) -> list[TeamDocument]:
        response = await self._call("GET", f"/tickers/{ticker}/documents")
        try:
            return _DOCUMENTS.validate_json(response.content)
        except ValidationError as exc:
            raise _unreadable(exc) from exc

    async def put_document(self, meta: DocumentMeta) -> PutResult:
        return await self._put_model(f"/documents/{meta.id}", DocumentUpload(meta=meta))

    async def put_file(self, sha256: str, path: Path) -> PutResult:
        size = (await asyncio.to_thread(path.stat)).st_size
        request = self._http.build_request(
            "PUT",
            f"/documents/{sha256}/file",
            content=_file_chunks(path),
            headers={
                "Content-Type": "application/octet-stream",
                "Content-Length": str(size),
            },
            timeout=self._file_timeout(),
        )
        return _parse(await self._send(request), PutResult)

    async def download_file(self, sha256: str, target: Path, max_bytes: int) -> int:
        """Stream the original into ``target``; returns its size. The caller checks the hash."""
        request = self._http.build_request(
            "GET", f"/documents/{sha256}/file", timeout=self._file_timeout()
        )
        response = await self._send(request, stream=True)
        size = 0
        try:
            declared = int(response.headers.get("Content-Length") or 0)
            if declared > max_bytes:
                raise TeamRejectedError(
                    f"File gốc lớn hơn giới hạn tải về ({max_bytes // (1 << 20)} MB)."
                )
            with target.open("wb") as handle:
                async for chunk in response.aiter_bytes(_STREAM_CHUNK):
                    size += len(chunk)
                    if size > max_bytes:
                        raise TeamRejectedError(
                            f"File gốc lớn hơn giới hạn tải về ({max_bytes // (1 << 20)} MB)."
                        )
                    handle.write(chunk)
        except httpx.HTTPError as exc:
            self.breaker.failure()
            raise TeamUnavailableError(
                "Mất kết nối khi tải file gốc.", detail=f"{type(exc).__name__}: {exc}"
            ) from exc
        finally:
            await response.aclose()
        return size

    async def put_fact_set(self, sha256: str, version: int, body: FactSetUpload) -> PutResult:
        return await self._put_model(f"/documents/{sha256}/fact-sets/{version}", body)

    async def latest_fact_set(self, sha256: str) -> FactSetDownload | None:
        return await self._get_or_none(f"/documents/{sha256}/fact-sets/latest", FactSetDownload)

    async def put_chunks(self, sha256: str, body: ChunkSetUpload) -> PutResult:
        return await self._put_model(f"/documents/{sha256}/chunks", body)

    async def put_vectors(self, sha256: str, body: VectorSetUpload) -> PutResult:
        return await self._put_model(f"/documents/{sha256}/vectors", body)

    async def get_chunks(self, sha256: str, model_id: str | None) -> ChunkSetDownload | None:
        params = {"model_id": model_id} if model_id else None
        return await self._get_or_none(f"/documents/{sha256}/chunks", ChunkSetDownload, params)

    async def put_pages(self, sha256: str, body: PageSetUpload) -> PutResult:
        return await self._put_model(f"/documents/{sha256}/pages", body)

    async def get_pages(self, sha256: str, start: int, end: int) -> list[OcrPage]:
        found = await self._get_or_none(
            f"/documents/{sha256}/pages", PageSetDownload, {"start": start, "end": end}
        )
        return found.pages if found else []

    # ------------------------------------------------------------------ market data

    @staticmethod
    def _window(provider: str, start: dt.date, end: dt.date) -> dict[str, str | int]:
        return {"provider": provider, "start": start.isoformat(), "end": end.isoformat()}

    async def market_eod(
        self, ticker: str, provider: str, start: dt.date, end: dt.date
    ) -> list[PriceBarEOD]:
        response = await self._call(
            "GET", f"/market/{ticker}/eod", params=self._window(provider, start, end)
        )
        return _parse(response, MarketBarsDownload).bars

    async def put_market_eod(self, ticker: str, bars: list[PriceBarEOD]) -> MarketUploadResult:
        body = MarketBarsUpload(bars=bars)
        response = await self._call(
            "POST", f"/market/{ticker}/eod", json=body.model_dump(mode="json")
        )
        return _parse(response, MarketUploadResult)

    async def market_foreign(
        self, ticker: str, provider: str, start: dt.date, end: dt.date
    ) -> list[ForeignTradingDay]:
        response = await self._call(
            "GET", f"/market/{ticker}/foreign", params=self._window(provider, start, end)
        )
        return _parse(response, ForeignDownload).days

    async def put_market_foreign(
        self, ticker: str, days: list[ForeignTradingDay]
    ) -> MarketUploadResult:
        body = ForeignUpload(days=days)
        response = await self._call(
            "POST", f"/market/{ticker}/foreign", json=body.model_dump(mode="json")
        )
        return _parse(response, MarketUploadResult)

    async def market_profile(self, ticker: str) -> ProfileDownload | None:
        return await self._get_or_none(f"/market/{ticker}/profile", ProfileDownload)

    async def put_market_profile(self, ticker: str, body: ProfileUpload) -> PutResult:
        return await self._put_model(f"/market/{ticker}/profile", body)

    # ------------------------------------------------------------------ reports

    async def share_report(self, body: ReportShare) -> PutResult:
        response = await self._call("POST", "/reports", json=body.model_dump(mode="json"))
        return _parse(response, PutResult)

    async def reports(
        self, ticker: str | None = None, q: str | None = None
    ) -> list[TeamReportSummary]:
        params: dict[str, str | int] = {"limit": MAX_REPORT_LIST}
        if ticker:
            params["ticker"] = ticker
        if q:
            params["q"] = q
        response = await self._call("GET", "/reports", params=params)
        return _parse(response, TeamReportList).reports

    async def report(self, report_id: str) -> TeamReportDownload | None:
        """None: the server has no such report, or it was withdrawn."""
        return await self._get_or_none(f"/reports/{report_id}", TeamReportDownload)

    async def withdraw_report(self, report_id: str) -> None:
        await self._call("DELETE", f"/reports/{report_id}")

    # ------------------------------------------------------------------ search

    async def search(self, body: TeamSearchRequest) -> TeamSearchResult:
        response = await self._call("POST", "/search", json=body.model_dump(mode="json"))
        return _parse(response, TeamSearchResult)


def _parse[M: BaseModel](response: httpx.Response, model: type[M]) -> M:
    try:
        return model.model_validate_json(response.content)
    except ValidationError as exc:
        raise _unreadable(exc) from exc


def _unreadable(exc: ValidationError) -> TeamIncompatibleError:
    return TeamIncompatibleError(
        "Máy chủ nhóm trả dữ liệu mà phiên bản spinxstock này không đọc được.",
        detail=str(exc)[:500],
    )


def _error_body(response: httpx.Response) -> ErrorBody | None:
    try:
        return ErrorBody.model_validate_json(response.content)
    except ValidationError:
        return None


def _error_text(response: httpx.Response) -> str | None:
    body = _error_body(response)
    return body.message if body else None


def _rejection(response: httpx.Response) -> TeamError:
    status = response.status_code
    body = _error_body(response)
    if body is not None:
        message = body.message
    elif status == 429:  # nginx's rate limit answers in HTML
        message = "Máy chủ nhóm đang nhận quá nhiều yêu cầu; sẽ thử lại sau."
    else:
        message = f"Máy chủ nhóm từ chối yêu cầu (HTTP {status})."
    code = body.code if body else None
    detail = body.detail if body else None
    if status == 401:
        return TeamAuthError(message, status=status, code=code, detail=detail)
    if code is ErrorCode.PROTOCOL_MISMATCH:
        return TeamIncompatibleError(message, status=status, code=code, detail=detail)
    return TeamRejectedError(message, status=status, code=code, detail=detail)
