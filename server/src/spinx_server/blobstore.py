"""Original document files, stored by content hash.

:class:`LocalFsBlobStore` keeps ``<root>/ab/<sha256>``. A file is streamed to a temporary name,
hashed on the way, and moved into place only when its hash and size are right, so a blob that
exists is always complete and correct. The server never opens a stored file for anything but
sending it back.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Protocol

#: What a document file may start with: PDF, or a ZIP container (xlsx/xlsm).
MAGIC_PREFIXES = (b"%PDF-", b"PK\x03\x04")
_MAGIC_LEN = max(len(m) for m in MAGIC_PREFIXES)


class BlobError(Exception):
    """The upload was refused; ``message`` is for the user."""


class BlobTooLargeError(BlobError):
    pass


class BlobStore(Protocol):
    def path(self, sha256: str) -> Path | None:
        """The stored file, or None."""
        ...

    async def put(self, sha256: str, chunks: AsyncIterator[bytes], max_bytes: int) -> int:
        """Store a stream as ``sha256``; returns its size. Raises :class:`BlobError`."""
        ...


class LocalFsBlobStore:
    def __init__(self, root: Path) -> None:
        self.root = root

    def _final(self, sha256: str) -> Path:
        return self.root / sha256[:2] / sha256

    def path(self, sha256: str) -> Path | None:
        final = self._final(sha256)
        return final if final.is_file() else None

    async def put(self, sha256: str, chunks: AsyncIterator[bytes], max_bytes: int) -> int:
        tmp_dir = self.root / ".tmp"
        await asyncio.to_thread(tmp_dir.mkdir, parents=True, exist_ok=True)
        tmp = tmp_dir / f"{uuid.uuid4().hex}.part"
        digest = hashlib.sha256()
        size = 0
        head = b""
        handle = await asyncio.to_thread(tmp.open, "wb")
        try:
            try:
                async for chunk in chunks:
                    if not chunk:
                        continue
                    size += len(chunk)
                    if size > max_bytes:
                        raise BlobTooLargeError(f"File lớn hơn {max_bytes // (1024 * 1024)} MB.")
                    if len(head) < _MAGIC_LEN:
                        head += chunk[: _MAGIC_LEN - len(head)]
                        if len(head) >= _MAGIC_LEN and not head.startswith(MAGIC_PREFIXES):
                            raise BlobError("File không phải PDF hoặc Excel (xlsx).")
                    digest.update(chunk)
                    await asyncio.to_thread(handle.write, chunk)
            finally:
                await asyncio.to_thread(handle.close)
            if not head.startswith(MAGIC_PREFIXES):
                raise BlobError("File không phải PDF hoặc Excel (xlsx).")
            if digest.hexdigest() != sha256:
                raise BlobError("Nội dung file không khớp mã băm SHA-256 đã khai báo.")
            final = self._final(sha256)
            await asyncio.to_thread(final.parent.mkdir, parents=True, exist_ok=True)
            await asyncio.to_thread(os.replace, tmp, final)
        except BaseException:
            await asyncio.to_thread(tmp.unlink, missing_ok=True)
            raise
        return size

    def verify(self, sha256: str) -> bool:
        """Re-hash a stored file (admin CLI ``verify-blobs``)."""
        final = self.path(sha256)
        if final is None:
            return False
        digest = hashlib.sha256()
        with final.open("rb") as handle:
            for block in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(block)
        return digest.hexdigest() == sha256
