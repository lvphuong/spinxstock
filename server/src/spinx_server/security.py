"""Passwords (Argon2id) and device tokens.

A device token is ``spx_`` + 43 base64url characters (256 random bits). It is short enough for the
Windows Credential Manager (2560 bytes) and opaque: the server stores only its SHA-256, so a
leaked database does not leak usable tokens. Hashing a 256-bit random value needs no salt or
slow hash.
"""

from __future__ import annotations

import hashlib
import re
import secrets
from functools import cache

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

TOKEN_PREFIX = "spx_"  # noqa: S105  # a prefix, not a secret
_TOKEN_RE = re.compile(r"^spx_[A-Za-z0-9_-]{43}$")
MIN_PASSWORD_LENGTH = 12

# argon2-cffi's default is the RFC 9106 low-memory profile: Argon2id, t=3, m=64 MiB, p=4.
_hasher = PasswordHasher()


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def needs_rehash(password_hash: str) -> bool:
    """True when the hash was made with weaker parameters than the current default."""
    try:
        return _hasher.check_needs_rehash(password_hash)
    except InvalidHashError:
        return True


@cache
def _dummy_hash() -> str:
    return _hasher.hash(secrets.token_urlsafe(16))


def burn_verify(password: str) -> None:
    """Spend the time of a real check, so an unknown username answers as slowly as a known one."""
    verify_password(_dummy_hash(), password)


def password_problem(password: str) -> str | None:
    """Why the admin CLI refuses a new password, or None."""
    if len(password) < MIN_PASSWORD_LENGTH:
        return f"Mật khẩu cần ít nhất {MIN_PASSWORD_LENGTH} ký tự."
    if password != password.strip():
        return "Mật khẩu không được bắt đầu hay kết thúc bằng khoảng trắng."
    return None


def new_token() -> str:
    return TOKEN_PREFIX + secrets.token_urlsafe(32)


def is_token(value: str) -> bool:
    return _TOKEN_RE.fullmatch(value) is not None


def token_hash(token: str) -> bytes:
    return hashlib.sha256(token.encode("ascii")).digest()


def parse_version(version: str) -> tuple[int, int, int] | None:
    """``0.1.0`` → (0, 1, 0). A suffix such as ``-beta`` is ignored; garbage gives None."""
    match = re.match(r"^(\d+)\.(\d+)\.(\d+)", version.strip())
    if match is None:
        return None
    major, minor, patch = (int(g) for g in match.groups())
    return major, minor, patch
