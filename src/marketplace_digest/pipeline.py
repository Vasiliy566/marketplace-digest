"""Concurrent pipeline orchestrator with bounded concurrency and idempotency."""

import asyncio
import hashlib
import logging
from collections.abc import Sequence
from pathlib import Path

from marketplace_digest.analyzer import AnalysisRules, analyze_store
from marketplace_digest.domain import DeliveryMode, DigestResult
from marketplace_digest.ingestion import load_sales_csv
from marketplace_digest.llm import DigestSynthesizer
from marketplace_digest.storage import DigestStore
from marketplace_digest.telegram import Notifier, render_telegram_html

logger = logging.getLogger(__name__)


def _compute_payload_hash(csv_bytes: bytes) -> str:
    return hashlib.sha256(csv_bytes).hexdigest()[:16]


class DigestPipeline:
    """Processes one or many store CSVs concurrently with bounded parallelism."""

    def __init__(
        self,
        rules: AnalysisRules,
        synthesizer: DigestSynthesizer,
        notifier: Notifier,
        store: DigestStore,
        max_concurrency: int = 8,
    ) -> None:
        self._rules = rules
        self._synthesizer = synthesizer
        self._notifier = notifier
        self._store = store
        self._semaphore = asyncio.Semaphore(max_concurrency)

    async def process_file(
        self,
        csv_path: Path,
        *,
        force: bool = False,
        record_state: bool = True,
    ) -> DigestResult:
        """Run ingestion -> rules -> LLM/fallback -> Telegram -> SQLite for one CSV."""
        async with self._semaphore:
            raw_bytes = await asyncio.to_thread(csv_path.read_bytes)
            payload_hash = _compute_payload_hash(raw_bytes)
            records = await load_sales_csv(csv_path)
            store_name = csv_path.stem
            analysis = analyze_store(store_name=store_name, records=records, rules=self._rules)

            if not force and await self._store.already_sent(
                store_name=store_name,
                report_date=analysis.report_date,
                payload_hash=payload_hash,
            ):
                logger.info(
                    "Skipping duplicate digest for store=%s date=%s hash=%s",
                    store_name,
                    analysis.report_date.isoformat(),
                    payload_hash,
                )
                return DigestResult(
                    store_name=store_name,
                    report_date=analysis.report_date,
                    payload_hash=payload_hash,
                    mode=DeliveryMode.DETERMINISTIC,
                    rendered_html="",
                    flagged_count=len(analysis.flagged_skus),
                    skipped_duplicate=True,
                )

            draft, mode = await self._synthesizer.synthesize(analysis)
            rendered = render_telegram_html(analysis, draft)
            await self._notifier.send(rendered)

            result = DigestResult(
                store_name=store_name,
                report_date=analysis.report_date,
                payload_hash=payload_hash,
                mode=mode,
                rendered_html=rendered,
                flagged_count=len(analysis.flagged_skus),
                skipped_duplicate=False,
            )

            if record_state:
                await self._store.record_sent(result)

            logger.info(
                "Delivered digest for store=%s date=%s flagged=%d mode=%s",
                store_name,
                analysis.report_date.isoformat(),
                len(analysis.flagged_skus),
                mode.value,
            )
            return result

    async def process_batch(
        self,
        csv_paths: Sequence[Path],
        *,
        timeout_sec: float,
        force: bool = False,
        record_state: bool = True,
    ) -> tuple[DigestResult, ...]:
        """Process multiple store CSVs concurrently inside a bounded TaskGroup."""
        await self._store.init()
        tasks: list[asyncio.Task[DigestResult]] = []
        async with asyncio.timeout(timeout_sec), asyncio.TaskGroup() as group:
            for path in csv_paths:
                tasks.append(
                    group.create_task(
                        self.process_file(path, force=force, record_state=record_state),
                    ),
                )
        return tuple(task.result() for task in tasks)
