"""Async SQLite repository for digest history and idempotency."""

import asyncio
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Final

import aiosqlite

from marketplace_digest.domain import DigestResult
from marketplace_digest.errors import StorageError

CREATE_TABLE_SQL: Final[str] = """
CREATE TABLE IF NOT EXISTS digest_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    store_name TEXT NOT NULL,
    report_date TEXT NOT NULL,
    payload_hash TEXT NOT NULL,
    mode TEXT NOT NULL,
    flagged_count INTEGER NOT NULL,
    rendered_html TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(store_name, report_date, payload_hash)
);
"""


class DigestStore:
    """Stores sent digests in SQLite to avoid duplicate Telegram notifications."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path

    async def init(self) -> None:
        """Create parent directory and schema if they do not exist."""
        try:
            await asyncio.to_thread(self._db_path.parent.mkdir, parents=True, exist_ok=True)
            async with aiosqlite.connect(self._db_path) as conn:
                await conn.execute(CREATE_TABLE_SQL)
                await conn.commit()
        except (OSError, aiosqlite.Error) as exc:
            msg = f"Failed to initialize SQLite storage at {self._db_path}: {exc}"
            raise StorageError(msg) from exc

    async def already_sent(self, store_name: str, report_date: date, payload_hash: str) -> bool:
        """Return True if an identical digest was already recorded."""
        query = (
            "SELECT 1 FROM digest_runs "
            "WHERE store_name = ? AND report_date = ? AND payload_hash = ? LIMIT 1"
        )
        try:
            async with (
                aiosqlite.connect(self._db_path) as conn,
                conn.execute(query, (store_name, report_date.isoformat(), payload_hash)) as cursor,
            ):
                row = await cursor.fetchone()
                return row is not None
        except aiosqlite.Error as exc:
            msg = f"Failed to query SQLite storage: {exc}"
            raise StorageError(msg) from exc

    async def record_sent(self, result: DigestResult) -> None:
        """Persist a delivered digest run."""
        sql = (
            "INSERT OR IGNORE INTO digest_runs ("
            "store_name, report_date, payload_hash, mode, flagged_count, rendered_html, created_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?)"
        )
        now_iso = datetime.now(tz=UTC).isoformat()
        try:
            async with aiosqlite.connect(self._db_path) as conn:
                await conn.execute(
                    sql,
                    (
                        result.store_name,
                        result.report_date.isoformat(),
                        result.payload_hash,
                        result.mode.value,
                        result.flagged_count,
                        result.rendered_html,
                        now_iso,
                    ),
                )
                await conn.commit()
        except aiosqlite.Error as exc:
            msg = f"Failed to save digest run to SQLite: {exc}"
            raise StorageError(msg) from exc
