"""Tests for Clean Architecture use cases, Langfuse fallback, idempotency, and batch concurrency."""

import json
from pathlib import Path

import httpx

from marketplace_digest.application.use_cases import (
    BatchDigestOrchestrator,
    DigestDependencies,
    RunStoreDigestUseCase,
)
from marketplace_digest.domain.models import (
    DigestActionItem,
    DigestDraft,
    DigestMode,
    PromptBundle,
    PromptSource,
    Severity,
    StoreAnalysis,
)
from marketplace_digest.infrastructure.csv_loader import CsvSalesLoader
from marketplace_digest.infrastructure.langfuse import (
    FilePromptProvider,
    LangfuseConfig,
    LangfusePromptProvider,
    NoopTraceRecorder,
)
from marketplace_digest.infrastructure.postgres_store import InMemoryDigestStore


class _MemoryNotifier:
    def __init__(self) -> None:
        self.messages: list[str] = []

    async def send(self, message_html: str) -> None:
        self.messages.append(message_html)


class _HallucinatingSynthesizer:
    async def synthesize(
        self,
        analysis: StoreAnalysis,
        prompts: PromptBundle,
    ) -> DigestDraft:
        _ = (analysis, prompts)
        return DigestDraft(
            summary_line="bad",
            items=(
                DigestActionItem(
                    sku="FAKE-404",
                    severity=Severity.HIGH,
                    headline="FAKE-404",
                    issue="hallucinated",
                    next_step="none",
                ),
            ),
            healthy_note="ok",
        )


async def test_use_case_falls_back_on_llm_hallucination_and_deduplicates() -> None:
    store = InMemoryDigestStore()
    notifier = _MemoryNotifier()
    deps = DigestDependencies(
        loader=CsvSalesLoader(),
        store=store,
        prompt_provider=FilePromptProvider(Path("prompts")),
        notifier=notifier,
        tracer=NoopTraceRecorder(),
        synthesizer=_HallucinatingSynthesizer(),
    )
    use_case = RunStoreDigestUseCase(deps)
    csv_path = Path("data/marketplace_sales.csv")

    first = await use_case.execute(csv_path)
    assert first.mode is DigestMode.DETERMINISTIC
    assert first.prompt_source is PromptSource.LOCAL_FILE
    assert first.skipped_duplicate is False
    assert len(notifier.messages) == 1

    second = await use_case.execute(csv_path)
    assert second.skipped_duplicate is True
    assert len(notifier.messages) == 1


async def test_langfuse_prompt_provider_loads_versioned_prompts() -> None:
    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("marketplace-digest-system"):
            return httpx.Response(200, text=json.dumps({"prompt": "SYS_FROM_LF", "version": 3}))
        if request.url.path.endswith("marketplace-digest-user"):
            return httpx.Response(200, text=json.dumps({"prompt": "USR_FROM_LF", "version": 5}))
        return httpx.Response(404)

    transport = httpx.MockTransport(_handler)
    async with httpx.AsyncClient(transport=transport) as client:
        provider = LangfusePromptProvider(
            client=client,
            config=LangfuseConfig(
                host="http://langfuse.local",
                public_key="pk-lf-test",
                secret_key="sk-lf-test",
            ),
            fallback=FilePromptProvider(Path("prompts")),
        )
        bundle = await provider.get_prompts()

    assert bundle.source is PromptSource.LANGFUSE
    assert bundle.version == "sys:v3/usr:v5"
    assert bundle.system_prompt == "SYS_FROM_LF"


async def test_langfuse_prompt_provider_falls_back_to_local_files_on_http_error() -> None:
    def _handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    transport = httpx.MockTransport(_handler)
    async with httpx.AsyncClient(transport=transport) as client:
        provider = LangfusePromptProvider(
            client=client,
            config=LangfuseConfig(
                host="http://langfuse.local",
                public_key="pk-lf-test",
                secret_key="sk-lf-test",
            ),
            fallback=FilePromptProvider(Path("prompts")),
        )
        bundle = await provider.get_prompts()

    assert bundle.source is PromptSource.LOCAL_FILE
    assert "SKU" in bundle.system_prompt


def _prepare_two_stores(tmp_path: Path) -> tuple[Path, Path]:
    source_bytes = Path("data/marketplace_sales.csv").read_bytes()
    store_a = tmp_path / "store_alpha.csv"
    store_b = tmp_path / "store_beta.csv"
    store_a.write_bytes(source_bytes)
    store_b.write_bytes(source_bytes)
    return store_a, store_b


async def test_batch_orchestrator_runs_multiple_stores_concurrently(tmp_path: Path) -> None:
    store_a, store_b = _prepare_two_stores(tmp_path)

    notifier = _MemoryNotifier()
    deps = DigestDependencies(
        loader=CsvSalesLoader(),
        store=InMemoryDigestStore(),
        prompt_provider=FilePromptProvider(Path("prompts")),
        notifier=notifier,
        tracer=NoopTraceRecorder(),
    )
    orchestrator = BatchDigestOrchestrator(
        use_case=RunStoreDigestUseCase(deps),
        max_concurrency=2,
        timeout_s=10.0,
    )
    results = await orchestrator.run_batch((store_a, store_b))

    assert [item.store_name for item in results] == ["store_alpha", "store_beta"]
    assert len(notifier.messages) == 2
