"""Async PostgreSQL idempotency store (asyncpg pool) + InMemory dry-run adapter."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Final

import asyncpg

from marketplace_digest.domain.errors import StorageError
from marketplace_digest.domain.models import DigestResult

SCHEMA_SQL: Final[str] = """
CREATE TABLE IF NOT EXISTS digest_runs (
    id BIGSERIAL PRIMARY KEY,
    store_name TEXT NOT NULL,
    report_date DATE NOT NULL,
    payload_hash TEXT NOT NULL,
    mode TEXT NOT NULL,
    prompt_source TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    flagged_count INTEGER NOT NULL,
    message_html TEXT NOT NULL,
    sent_at TIMESTAMPTZ NOT NULL,
    UNIQUE(store_name, report_date, payload_hash)
);
CREATE INDEX IF NOT EXISTS idx_digest_runs_store_date
    ON digest_runs (store_name, report_date DESC);
"""


@dataclass(frozen=True, slots=True)
class PostgresConfig:
    """Connection pool settings for PostgreSQL."""

    dsn: str
    min_size: int = 2
    max_size: int = 10


class PostgresDigestStore:
    """DigestStorePort backed by asyncpg connection pool with UNIQUE idempotency."""

    def __init__(self, pool: asyncpg.Pool[asyncpg.Record]) -> None:
        self._pool = pool

    @classmethod
    async def connect(cls, config: PostgresConfig) -> PostgresDigestStore:
        """Create an asyncpg pool and ensure the idempotency schema exists."""
        try:
            pool = await asyncpg.create_pool(
                dsn=config.dsn,
                min_size=config.min_size,
                max_size=config.max_size,
            )
            async with pool.acquire() as conn:
                await conn.execute(SCHEMA_SQL)
        except (asyncpg.PostgresError, OSError) as exc:
            msg = f"Failed to initialize PostgreSQL store: {exc}"
            raise StorageError(msg) from exc
        return cls(pool)

    async def close(self) -> None:
        await self._pool.close()

    async def already_sent(self, store_name: str, report_date: date, payload_hash: str) -> bool:
        query = """
            SELECT 1 FROM digest_runs
            WHERE store_name = $1 AND report_date = $2 AND payload_hash = $3
            LIMIT 1
        """
        try:
            async with self._pool.acquire() as conn:
                row = await conn.fetchrow(query, store_name, report_date, payload_hash)
        except asyncpg.PostgresError as exc:
            msg = f"Failed to check digest idempotency in PostgreSQL: {exc}"
            raise StorageError(msg) from exc
        return row is not None

    async def record_sent(self, result: DigestResult) -> None:
        query = """
            INSERT INTO digest_runs (
                store_name, report_date, payload_hash, mode,
                prompt_source, prompt_version, flagged_count, message_html, sent_at
            ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
            ON CONFLICT (store_name, report_date, payload_hash) DO NOTHING
        """
        try:
            async with self._pool.acquire() as conn:
                await conn.execute(
                    query,
                    result.store_name,
                    result.report_date,
                    result.payload_hash,
                    result.mode.value,
                    result.prompt_source.value,
                    result.prompt_version,
                    result.flagged_count,
                    result.message_html,
                    datetime.now(UTC),
                )
        except asyncpg.PostgresError as exc:
            msg = f"Failed to persist digest run in PostgreSQL: {exc}"
            raise StorageError(msg) from exc


class InMemoryDigestStore:
    """Zero-dependency DigestStorePort for --dry-run and unit tests."""

    def __init__(self) -> None:
        self._keys: set[tuple[str, date, str]] = set()
        self.records: list[DigestResult] = []

    async def already_sent(self, store_name: str, report_date: date, payload_hash: str) -> bool:
        return (store_name, report_date, payload_hash) in self._keys

    async def record_sent(self, result: DigestResult) -> None:
        self._keys.add((result.store_name, result.report_date, result.payload_hash))
        self.records.append(result)
