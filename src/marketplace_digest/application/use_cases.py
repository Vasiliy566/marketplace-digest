"""Application use cases with bounded async concurrency (TaskGroup + Semaphore)."""

import asyncio
import logging
from dataclasses import dataclass, field
from pathlib import Path

from marketplace_digest.application.ports import (
    DigestStorePort,
    LlmSynthesizerPort,
    NotifierPort,
    PromptProviderPort,
    SalesLoaderPort,
    TraceRecorderPort,
)
from marketplace_digest.domain.analyzer import AnalysisThresholds, analyze_store
from marketplace_digest.domain.errors import GuardrailViolationError, LlmSynthesisError
from marketplace_digest.domain.guardrails import (
    build_deterministic_draft,
    render_telegram_html,
    validate_draft_grounding,
)
from marketplace_digest.domain.models import (
    DigestDraft,
    DigestMode,
    DigestResult,
    PromptBundle,
    StoreAnalysis,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class DigestDependencies:
    """Injected ports for RunStoreDigestUseCase."""

    loader: SalesLoaderPort
    store: DigestStorePort
    prompt_provider: PromptProviderPort
    notifier: NotifierPort
    tracer: TraceRecorderPort
    synthesizer: LlmSynthesizerPort | None = None
    thresholds: AnalysisThresholds = field(default_factory=AnalysisThresholds)


class RunStoreDigestUseCase:
    """Executes the end-to-end digest flow for a single marketplace store."""

    def __init__(self, deps: DigestDependencies) -> None:
        self._deps = deps

    async def execute(self, csv_path: Path, *, force: bool = False) -> DigestResult:
        """Load CSV -> deterministic analysis -> idempotency check -> LLM+guardrail -> deliver."""
        store_name = csv_path.stem
        records, payload_hash = await self._deps.loader.load(csv_path)
        analysis = analyze_store(store_name, records, self._deps.thresholds)
        prompts = await self._deps.prompt_provider.get_prompts()

        if not force and await self._deps.store.already_sent(
            store_name=store_name,
            report_date=analysis.report_date,
            payload_hash=payload_hash,
        ):
            logger.info(
                "Skipping duplicate digest for store=%s date=%s hash=%s",
                store_name,
                analysis.report_date.isoformat(),
                payload_hash[:12],
            )
            return DigestResult(
                store_name=store_name,
                report_date=analysis.report_date,
                payload_hash=payload_hash,
                mode=DigestMode.DETERMINISTIC,
                prompt_source=prompts.source,
                prompt_version=prompts.version,
                flagged_count=len(analysis.flagged_skus),
                message_html="",
                skipped_duplicate=True,
            )

        draft, mode = await self._build_verified_draft(analysis, prompts)
        message_html = render_telegram_html(analysis, draft)

        result = DigestResult(
            store_name=store_name,
            report_date=analysis.report_date,
            payload_hash=payload_hash,
            mode=mode,
            prompt_source=prompts.source,
            prompt_version=prompts.version,
            flagged_count=len(analysis.flagged_skus),
            message_html=message_html,
            skipped_duplicate=False,
        )

        await self._deps.notifier.send(message_html)
        await self._deps.store.record_sent(result)
        await self._deps.tracer.record_digest_trace(analysis, result)

        logger.info(
            "Delivered digest store=%s date=%s flagged=%d mode=%s prompt=%s:%s",
            store_name,
            analysis.report_date.isoformat(),
            result.flagged_count,
            result.mode.value,
            result.prompt_source.value,
            result.prompt_version,
        )
        return result

    async def _build_verified_draft(
        self,
        analysis: StoreAnalysis,
        prompts: PromptBundle,
    ) -> tuple[DigestDraft, DigestMode]:
        if self._deps.synthesizer is None or not analysis.flagged_skus:
            return build_deterministic_draft(analysis), DigestMode.DETERMINISTIC

        try:
            draft = await self._deps.synthesizer.synthesize(analysis, prompts)
            validate_draft_grounding(draft, analysis)
        except (LlmSynthesisError, GuardrailViolationError) as exc:
            logger.warning(
                "Falling back to deterministic digest for store=%s: %s",
                analysis.store_name,
                exc,
            )
            return build_deterministic_draft(analysis), DigestMode.DETERMINISTIC

        return draft, DigestMode.LLM


class BatchDigestOrchestrator:
    """Processes 1..N store CSV files concurrently with bounded semaphore and timeout."""

    def __init__(
        self,
        use_case: RunStoreDigestUseCase,
        *,
        max_concurrency: int,
        timeout_s: float,
    ) -> None:
        self._use_case = use_case
        self._max_concurrency = max_concurrency
        self._timeout_s = timeout_s

    async def run_batch(
        self,
        csv_paths: tuple[Path, ...],
        *,
        force: bool = False,
    ) -> tuple[DigestResult, ...]:
        """Run all stores under asyncio.TaskGroup with backpressure semaphore."""
        semaphore = asyncio.Semaphore(self._max_concurrency)
        results: list[DigestResult | None] = [None] * len(csv_paths)

        async def _worker(index: int, path: Path) -> None:
            async with semaphore:
                results[index] = await self._use_case.execute(path, force=force)

        async with asyncio.timeout(self._timeout_s), asyncio.TaskGroup() as group:
            for index, path in enumerate(csv_paths):
                group.create_task(_worker(index, path))

        return tuple(item for item in results if item is not None)
