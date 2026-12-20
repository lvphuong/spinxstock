"""Team tables of the local database: the upload queue and when each ticker was last checked.

Both are kept per server URL: signing in to another server neither sends it what was queued for
the first one nor trusts the first one's check times.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Collection
from dataclasses import dataclass
from enum import StrEnum

from spinx_backend.storage.db import Database

MAX_ERROR_CHARS = 500


class OutboxKind(StrEnum):
    DOCUMENT = "document"  # a document with its file, facts, chunks, vectors and OCR pages
    # market data fetched from the provider; object_id "TICKER:start:end" (profile: "TICKER")
    EOD = "eod"
    FOREIGN = "foreign"
    PROFILE = "profile"


MARKET_KINDS = frozenset({OutboxKind.EOD, OutboxKind.FOREIGN, OutboxKind.PROFILE})


class OutboxState(StrEnum):
    PENDING = "pending"
    FAILED = "failed"  # the server refused it; waits for the user to retry


@dataclass(frozen=True, slots=True)
class OutboxItem:
    id: int
    kind: OutboxKind
    object_id: str
    attempts: int


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


class TeamStore:
    def __init__(self, db: Database, server_url: str) -> None:
        self._db = db
        self.server_url = server_url

    # ------------------------------------------------------------------ outbox

    def enqueue(self, kind: OutboxKind, object_ids: list[str]) -> int:
        """Queue uploads (an item already queued is left as it is). Returns how many are new."""
        now = _now().isoformat()
        added = 0
        with self._db.transaction() as conn:
            for object_id in object_ids:
                added += conn.execute(
                    "INSERT OR IGNORE INTO team_outbox (server_url, kind, object_id, created_at, "
                    "next_attempt_at) VALUES (?, ?, ?, ?, ?)",
                    (self.server_url, kind.value, object_id, now, now),
                ).rowcount
        return added

    @staticmethod
    def _kinds(kinds: Collection[OutboxKind] | None) -> str:
        """The kinds to match (None: all), as one JSON parameter for ``json_each``."""
        chosen = OutboxKind if kinds is None else kinds
        return json.dumps(sorted(k.value for k in chosen))

    def due(
        self,
        limit: int = 20,
        now: dt.datetime | None = None,
        kinds: Collection[OutboxKind] | None = None,
    ) -> list[OutboxItem]:
        rows = self._db.query(
            "SELECT id, kind, object_id, attempts FROM team_outbox WHERE server_url = ? "
            "AND state = 'pending' AND next_attempt_at <= ? "
            "AND kind IN (SELECT value FROM json_each(?)) "
            "ORDER BY next_attempt_at, id LIMIT ?",
            (self.server_url, (now or _now()).isoformat(), self._kinds(kinds), limit),
        )
        return [
            OutboxItem(int(r["id"]), OutboxKind(r["kind"]), str(r["object_id"]), int(r["attempts"]))
            for r in rows
        ]

    def next_due_at(self, kinds: Collection[OutboxKind] | None = None) -> dt.datetime | None:
        rows = self._db.query(
            "SELECT MIN(next_attempt_at) AS at FROM team_outbox "
            "WHERE server_url = ? AND state = 'pending' "
            "AND kind IN (SELECT value FROM json_each(?))",
            (self.server_url, self._kinds(kinds)),
        )
        at = rows[0]["at"]
        return dt.datetime.fromisoformat(at) if at else None

    def drop(self, kinds: Collection[OutboxKind]) -> int:
        """Forget queued items of these kinds (pending or failed). Returns how many."""
        with self._db.transaction() as conn:
            return conn.execute(
                "DELETE FROM team_outbox WHERE server_url = ? "
                "AND kind IN (SELECT value FROM json_each(?))",
                (self.server_url, self._kinds(kinds)),
            ).rowcount

    def done(self, item_id: int) -> None:
        with self._db.transaction() as conn:
            conn.execute("DELETE FROM team_outbox WHERE id = ?", (item_id,))

    def retry_later(self, item_id: int, error: str, delay: dt.timedelta) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE team_outbox SET attempts = attempts + 1, last_error = ?, "
                "next_attempt_at = ? WHERE id = ?",
                (error[:MAX_ERROR_CHARS], (_now() + delay).isoformat(), item_id),
            )

    def fail(self, item_id: int, error: str) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE team_outbox SET attempts = attempts + 1, state = 'failed', "
                "last_error = ? WHERE id = ?",
                (error[:MAX_ERROR_CHARS], item_id),
            )

    def retry_failed(self) -> int:
        with self._db.transaction() as conn:
            return conn.execute(
                "UPDATE team_outbox SET state = 'pending', next_attempt_at = ? "
                "WHERE server_url = ? AND state = 'failed'",
                (_now().isoformat(), self.server_url),
            ).rowcount

    def counts(self) -> tuple[int, int]:
        """``(pending, failed)``."""
        rows = self._db.query(
            "SELECT state, COUNT(*) AS n FROM team_outbox WHERE server_url = ? GROUP BY state",
            (self.server_url,),
        )
        by_state = {str(r["state"]): int(r["n"]) for r in rows}
        return by_state.get(OutboxState.PENDING, 0), by_state.get(OutboxState.FAILED, 0)

    def last_failure(self) -> str | None:
        rows = self._db.query(
            "SELECT last_error FROM team_outbox WHERE server_url = ? AND state = 'failed' "
            "ORDER BY id DESC LIMIT 1",
            (self.server_url,),
        )
        return rows[0]["last_error"] if rows else None

    # ------------------------------------------------------------------ ticker checks

    def checked_at(self, ticker: str) -> dt.datetime | None:
        rows = self._db.query(
            "SELECT checked_at FROM team_sync_state WHERE server_url = ? AND ticker = ?",
            (self.server_url, ticker),
        )
        return dt.datetime.fromisoformat(rows[0]["checked_at"]) if rows else None

    def mark_checked(self, ticker: str, at: dt.datetime | None = None) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO team_sync_state (server_url, ticker, checked_at) "
                "VALUES (?, ?, ?)",
                (self.server_url, ticker, (at or _now()).isoformat()),
            )
