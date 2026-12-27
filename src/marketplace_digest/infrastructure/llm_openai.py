"""Async OpenAI-compatible LLM synthesizer with retries and Pydantic validation."""

import asyncio
import json
import logging
from dataclasses import dataclass
from typing import Final

import httpx
from pydantic import BaseModel, ConfigDict, ValidationError

from marketplace_digest.domain.errors import LlmSynthesisError
from marketplace_digest.domain.models import DigestDraft, PromptBundle, StoreAnalysis

logger = logging.getLogger(__name__)

RETRYABLE_STATUS_CODES: Final[frozenset[int]] = frozenset({429, 500, 502, 503, 504})
HTTP_ERROR_THRESHOLD: Final[int] = 400
DEFAULT_MAX_RETRIES: Final[int] = 3
BASE_BACKOFF_S: Final[float] = 0.8


class _ChatMessage(BaseModel):
    model_config = ConfigDict(extra="ignore")

    content: str | None = None


class _ChatChoice(BaseModel):
    model_config = ConfigDict(extra="ignore")

    message: _ChatMessage


class _ChatCompletionResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")

    choices: list[_ChatChoice]


@dataclass(frozen=True, slots=True)
class LlmConfig:
    """Connection parameters for an OpenAI-compatible Chat Completions endpoint."""

    base_url: str
    api_key: str
    model: str
    max_retries: int = DEFAULT_MAX_RETRIES


class OpenAICompatibleSynthesizer:
    """LlmSynthesizerPort using httpx.AsyncClient with connection pooling and retries."""

    def __init__(self, client: httpx.AsyncClient, config: LlmConfig) -> None:
        self._client = client
        self._config = config

    async def synthesize(
        self,
        analysis: StoreAnalysis,
        prompts: PromptBundle,
    ) -> DigestDraft:
        facts_json = analysis.model_dump_json(indent=2)
        user_prompt = prompts.user_template.replace("{{ANALYSIS_JSON}}", facts_json)

        payload = {
            "model": self._config.model,
            "temperature": 0.1,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": prompts.system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        headers = {
            "Authorization": f"Bearer {self._config.api_key}",
            "Content-Type": "application/json",
        }
        url = f"{self._config.base_url.rstrip('/')}/chat/completions"

        response_text = await self._post_with_retries(url, headers, payload)
        return self._parse_draft(response_text)

    async def _post_with_retries(
        self,
        url: str,
        headers: dict[str, str],
        payload: dict[str, object],
    ) -> str:
        last_error: Exception | None = None
        for attempt in range(1, self._config.max_retries + 1):
            try:
                response = await self._client.post(url, headers=headers, json=payload)
            except httpx.HTTPError as exc:
                last_error = exc
                logger.warning("LLM HTTP error attempt %d: %s", attempt, exc)
            else:
                if response.status_code not in RETRYABLE_STATUS_CODES:
                    if response.status_code >= HTTP_ERROR_THRESHOLD:
                        msg = f"LLM API returned HTTP {response.status_code}: {response.text[:300]}"
                        raise LlmSynthesisError(msg)
                    return response.text
                logger.warning("LLM transient HTTP %d on attempt %d", response.status_code, attempt)

            if attempt < self._config.max_retries:
                await asyncio.sleep(BASE_BACKOFF_S * (2 ** (attempt - 1)))

        msg = f"LLM API failed after {self._config.max_retries} attempts: {last_error}"
        raise LlmSynthesisError(msg)

    @staticmethod
    def _parse_draft(raw_response: str) -> DigestDraft:
        try:
            completion = _ChatCompletionResponse.model_validate_json(raw_response)
            if not completion.choices or not completion.choices[0].message.content:
                msg = "LLM returned empty choices/content"
                raise LlmSynthesisError(msg)
            content = completion.choices[0].message.content
            parsed_json = json.loads(content)
            return DigestDraft.model_validate(parsed_json)
        except (ValidationError, json.JSONDecodeError) as exc:
            msg = f"Failed to parse structured DigestDraft from LLM: {exc}"
            raise LlmSynthesisError(msg) from exc
