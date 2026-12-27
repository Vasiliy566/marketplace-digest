"""Clean Architecture ports (structural Protocols) decoupling use cases from I/O."""

from datetime import date
from pathlib import Path
from typing import Protocol

from marketplace_digest.domain.models import (
    DigestDraft,
    DigestResult,
    PromptBundle,
    SalesRecord,
    StoreAnalysis,
)


class SalesLoaderPort(Protocol):
    """Loads validated daily sales records and computes payload hash."""

    async def load(self, source: Path) -> tuple[tuple[SalesRecord, ...], str]: ...


class DigestStorePort(Protocol):
    """Idempotent persistence boundary (PostgreSQL in prod, InMemory in dry-run/tests)."""

    async def already_sent(self, store_name: str, report_date: date, payload_hash: str) -> bool: ...

    async def record_sent(self, result: DigestResult) -> None: ...


class PromptProviderPort(Protocol):
    """Fetches versioned system/user prompts (Langfuse with local file fallback)."""

    async def get_prompts(self) -> PromptBundle: ...


class LlmSynthesizerPort(Protocol):
    """Synthesizes a concise DigestDraft from deterministic StoreAnalysis JSON."""

    async def synthesize(
        self,
        analysis: StoreAnalysis,
        prompts: PromptBundle,
    ) -> DigestDraft: ...


class NotifierPort(Protocol):
    """Delivers rendered HTML digest (Telegram Bot API or stdout dry-run)."""

    async def send(self, message_html: str) -> None: ...


class TraceRecorderPort(Protocol):
    """Records observability traces for prompt & LLM runs (Langfuse or noop)."""

    async def record_digest_trace(
        self,
        analysis: StoreAnalysis,
        result: DigestResult,
    ) -> None: ...
