"""Langfuse Prompt Management & Observability adapters + local file fallback."""

import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final
from urllib.parse import quote
from uuid import uuid4

import httpx
from pydantic import BaseModel, ConfigDict, ValidationError

from marketplace_digest.domain.errors import PromptLoadError
from marketplace_digest.domain.models import (
    DigestResult,
    PromptBundle,
    PromptSource,
    StoreAnalysis,
)

logger = logging.getLogger(__name__)

SYSTEM_PROMPT_NAME: Final[str] = "marketplace-digest-system"
USER_PROMPT_NAME: Final[str] = "marketplace-digest-user"
HTTP_ERROR_THRESHOLD: Final[int] = 400


class _LangfusePromptPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    prompt: str
    version: int


@dataclass(frozen=True, slots=True)
class LangfuseConfig:
    """Connection settings for Langfuse REST API."""

    host: str
    public_key: str
    secret_key: str
    label: str = "production"


def _read_local_prompts_sync(prompts_dir: Path) -> PromptBundle:
    system_path = prompts_dir / "system.md"
    user_path = prompts_dir / "user.md"
    try:
        system_text = system_path.read_text(encoding="utf-8").strip()
        user_text = user_path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        msg = f"Failed to read local prompts from {prompts_dir}: {exc}"
        raise PromptLoadError(msg) from exc

    return PromptBundle(
        system_prompt=system_text,
        user_template=user_text,
        source=PromptSource.LOCAL_FILE,
        version="local",
    )


class FilePromptProvider:
    """PromptProviderPort reading version-controlled Markdown templates from disk."""

    def __init__(self, prompts_dir: Path) -> None:
        self._prompts_dir = prompts_dir

    async def get_prompts(self) -> PromptBundle:
        return await asyncio.to_thread(_read_local_prompts_sync, self._prompts_dir)


class LangfusePromptProvider:
    """Fetches labeled prompts from Langfuse UI API with graceful fallback to local files."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        config: LangfuseConfig,
        fallback: FilePromptProvider,
    ) -> None:
        self._client = client
        self._config = config
        self._fallback = fallback

    async def get_prompts(self) -> PromptBundle:
        try:
            system_payload, user_payload = await asyncio.gather(
                self._fetch_prompt(SYSTEM_PROMPT_NAME),
                self._fetch_prompt(USER_PROMPT_NAME),
            )
        except (httpx.HTTPError, PromptLoadError) as exc:
            logger.warning(
                "Langfuse prompt fetch failed (%s); falling back to local prompts/",
                exc,
            )
            return await self._fallback.get_prompts()

        return PromptBundle(
            system_prompt=system_payload.prompt.strip(),
            user_template=user_payload.prompt.strip(),
            source=PromptSource.LANGFUSE,
            version=f"sys:v{system_payload.version}/usr:v{user_payload.version}",
        )

    async def _fetch_prompt(self, name: str) -> _LangfusePromptPayload:
        base = self._config.host.rstrip("/")
        url = f"{base}/api/public/v2/prompts/{quote(name, safe='')}"
        response = await self._client.get(
            url,
            params={"label": self._config.label},
            auth=(self._config.public_key, self._config.secret_key),
        )
        if response.status_code >= HTTP_ERROR_THRESHOLD:
            msg = f"Langfuse returned HTTP {response.status_code} for prompt '{name}'"
            raise PromptLoadError(msg)
        try:
            return _LangfusePromptPayload.model_validate_json(response.text)
        except ValidationError as exc:
            msg = f"Invalid Langfuse prompt payload for '{name}': {exc}"
            raise PromptLoadError(msg) from exc


class LangfuseTraceRecorder:
    """Non-blocking observability adapter emitting digest trace events to Langfuse."""

    def __init__(self, client: httpx.AsyncClient, config: LangfuseConfig) -> None:
        self._client = client
        self._config = config

    async def record_digest_trace(
        self,
        analysis: StoreAnalysis,
        result: DigestResult,
    ) -> None:
        trace_id = str(uuid4())
        now_iso = datetime.now(UTC).isoformat()
        payload = {
            "batch": [
                {
                    "id": str(uuid4()),
                    "type": "trace-create",
                    "timestamp": now_iso,
                    "body": {
                        "id": trace_id,
                        "name": "marketplace-morning-digest",
                        "tags": [result.mode.value, result.prompt_source.value],
                        "metadata": {
                            "store_name": analysis.store_name,
                            "report_date": analysis.report_date.isoformat(),
                            "total_skus": analysis.total_skus,
                            "flagged_skus": result.flagged_count,
                            "prompt_version": result.prompt_version,
                            "payload_hash": result.payload_hash[:12],
                        },
                        "output": result.message_html,
                    },
                }
            ]
        }
        url = f"{self._config.host.rstrip('/')}/api/public/ingestion"
        try:
            response = await self._client.post(
                url,
                json=payload,
                auth=(self._config.public_key, self._config.secret_key),
            )
            if response.status_code >= HTTP_ERROR_THRESHOLD:
                logger.warning("Langfuse trace ingestion HTTP %d", response.status_code)
        except httpx.HTTPError as exc:
            logger.warning("Langfuse trace ingestion failed: %s", exc)


class NoopTraceRecorder:
    """No-op TraceRecorderPort used when Langfuse credentials are not configured."""

    async def record_digest_trace(
        self,
        analysis: StoreAnalysis,
        result: DigestResult,
    ) -> None:
        _ = (analysis, result)
