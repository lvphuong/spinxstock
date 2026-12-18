"""Password hashing, device tokens and version parsing: no database needed."""

from __future__ import annotations

import pytest
from argon2 import PasswordHasher

from spinx_server.security import (
    hash_password,
    is_token,
    needs_rehash,
    new_token,
    parse_version,
    password_problem,
    token_hash,
    verify_password,
)


def test_token_is_opaque_short_and_random() -> None:
    tokens = {new_token() for _ in range(50)}
    assert len(tokens) == 50
    for token in tokens:
        assert is_token(token)
        assert token.startswith("spx_")
        assert len(token) == 47  # fits the 2560-byte Credential Manager blob with room to spare
    assert not is_token("spx_short")
    assert not is_token("Bearer " + next(iter(tokens)))
    assert not is_token(next(iter(tokens)) + "x")


def test_only_the_token_hash_is_stored() -> None:
    token = new_token()
    digest = token_hash(token)
    assert len(digest) == 32
    assert digest == token_hash(token)
    assert token.encode() not in digest


def test_password_hash_is_argon2id_and_verifies() -> None:
    stored = hash_password("correct horse battery staple")
    assert stored.startswith("$argon2id$")
    assert verify_password(stored, "correct horse battery staple")
    assert not verify_password(stored, "correct horse battery stapler")
    assert not verify_password("not a hash", "anything")
    assert not needs_rehash(stored)
    weak = PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1).hash("x" * 12)
    assert needs_rehash(weak)


@pytest.mark.parametrize(
    ("password", "ok"),
    [("short", False), ("twelve chars", True), (" leading space x", False), ("x" * 40, True)],
)
def test_password_rules(password: str, ok: bool) -> None:
    assert (password_problem(password) is None) is ok


@pytest.mark.parametrize(
    ("text", "parsed"),
    [
        ("0.1.0", (0, 1, 0)),
        ("1.12.3", (1, 12, 3)),
        ("0.2.0-beta.1", (0, 2, 0)),
        ("", None),
        ("v1", None),
        ("1.2", None),
    ],
)
def test_parse_version(text: str, parsed: tuple[int, int, int] | None) -> None:
    assert parse_version(text) == parsed
