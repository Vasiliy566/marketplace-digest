"""LLM synthesis client with factual guardrails and deterministic fallback."""

import asyncio
import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Protocol

import httpx
from pydantic import BaseModel, ValidationError

from marketplace_digest.domain import (
    DeliveryMode,
    DigestDraft,
    DigestItem,
    Severity,
    SignalKind,
    SkuAnalysis,
    StoreAnalysis,
)
from marketplace_digest.errors import LlmClientError, LlmGuardrailError, PromptLoadError

logger = logging.getLogger(__name__)

RETRYABLE_STATUS_CODES: Final[frozenset[int]] = frozenset({429, 500, 502, 503, 504})
HTTP_ERROR_THRESHOLD: Final[int] = 400
BASE_RETRY_DELAY_SEC: Final[float] = 1.0

ACTION_HINTS: Final[dict[SignalKind, str]] = {
    SignalKind.ZERO_SALES_WITH_ADS: (
        "Срочно поставить рекламу на паузу и проверить карточку "
        "(наличие, цену, отзывы, блокировки)."
    ),
    SignalKind.HIGH_DRR: (
        "Снизить ставки / отключить неэффективные ключи в рекламе, проверить конверсию карточки."
    ),
    SignalKind.LOW_STOCK: (
        "Запланировать допоставку сегодня и при необходимости притормозить рекламу до пополнения."
    ),
    SignalKind.REVENUE_DROP: (
        "Проверить позиции в выдаче, цены конкурентов и свежие отзывы — выяснить причину просадки."
    ),
}


@dataclass(frozen=True)
class LlmConfig:
    """Connection and model settings for OpenAI-compatible chat completions."""

    api_key: str
    base_url: str
    model: str
    prompts_dir: Path
    max_retries: int = 3


class _ChatMessage(BaseModel):
    content: str


class _ChatChoice(BaseModel):
    message: _ChatMessage


class _ChatCompletionResponse(BaseModel):
    choices: list[_ChatChoice]


class DigestSynthesizer(Protocol):
    """Contract for generating a structured daily digest from store analysis."""

    async def synthesize(self, analysis: StoreAnalysis) -> tuple[DigestDraft, DeliveryMode]:
        """Produce a validated digest draft and indicate the synthesis mode."""


def build_deterministic_draft(analysis: StoreAnalysis) -> DigestDraft:
    """Create a factual digest directly from rules without calling an LLM."""
    if not analysis.flagged_skus:
        return DigestDraft(
            headline=f"Все {analysis.total_skus} SKU в норме, срочных действий нет.",
            items=[],
            healthy_note="По всем товарам ДРР, остатки и динамика выручки в целевых границах.",
        )

    items = [_build_deterministic_item(sku_item) for sku_item in analysis.flagged_skus]
    high_count = sum(1 for item in items if item.priority is Severity.HIGH)
    headline = (
        f"Требуют внимания {len(items)} из {analysis.total_skus} SKU "
        f"(срочных: {high_count}), общий ДРР {analysis.overall_drr_percent:.1f}%."
    )
    healthy_note = (
        f"Остальные {len(analysis.healthy_skus)} SKU в норме — без аномалий по ДРР и остаткам."
    )
    return DigestDraft(headline=headline, items=items, healthy_note=healthy_note)


def _build_deterministic_item(sku_item: SkuAnalysis) -> DigestItem:
    problem_parts = [f"{sig.metric_label}: {sig.current_value}" for sig in sku_item.signals]
    actions = [ACTION_HINTS[sig.kind] for sig in sku_item.signals]
    return DigestItem(
        sku=sku_item.sku,
        priority=sku_item.max_severity,
        problem="; ".join(problem_parts),
        action=" ".join(dict.fromkeys(actions)),
    )


def validate_draft_grounding(draft: DigestDraft, analysis: StoreAnalysis) -> None:
    """Verify that the LLM did not hallucinate or silently drop flagged SKUs."""
    expected_skus = {item.sku for item in analysis.flagged_skus}
    actual_skus = {item.sku for item in draft.items}

    hallucinated = actual_skus - expected_skus
    if hallucinated:
        msg = f"LLM output contains unexpected SKUs: {sorted(hallucinated)}"
        raise LlmGuardrailError(msg)

    missing = expected_skus - actual_skus
    if missing:
        msg = f"LLM output dropped flagged SKUs: {sorted(missing)}"
        raise LlmGuardrailError(msg)


def _load_prompt_text(prompts_dir: Path, filename: str) -> str:
    path = prompts_dir / filename
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        msg = f"Cannot load prompt file {path}: {exc}"
        raise PromptLoadError(msg) from exc


def _serialize_signals(analysis: StoreAnalysis) -> str:
    payload = [
        {
            "sku": item.sku,
            "name": item.name,
            "orders": item.orders,
            "revenue_rub": float(item.revenue),
            "ad_spend_rub": float(item.ad_spend),
            "stock": item.stock,
            "drr_percent": item.drr_percent,
            "days_of_supply": item.days_of_supply,
            "revenue_change_percent": item.revenue_change_percent,
            "signals": [
                {
                    "kind": sig.kind.value,
                    "severity": sig.severity.value,
                    "metric": sig.metric_label,
                    "value": sig.current_value,
                    "threshold": sig.threshold_label,
                }
                for sig in item.signals
            ],
        }
        for item in analysis.flagged_skus
    ]
    return json.dumps(payload, ensure_ascii=False, indent=2)


class DeterministicSynthesizer:
    """Zero-token synthesizer used when LLM_API_KEY is not configured."""

    async def synthesize(self, analysis: StoreAnalysis) -> tuple[DigestDraft, DeliveryMode]:
        return build_deterministic_draft(analysis), DeliveryMode.DETERMINISTIC


class OpenAICompatibleSynthesizer:
    """Async OpenAI-compatible LLM synthesizer with retries and factual guardrails."""

    def __init__(self, client: httpx.AsyncClient, config: LlmConfig) -> None:
        self._client = client
        self._api_key = config.api_key
        self._endpoint = f"{config.base_url.rstrip('/')}/chat/completions"
        self._model = config.model
        self._prompts_dir = config.prompts_dir
        self._max_retries = config.max_retries

    async def synthesize(self, analysis: StoreAnalysis) -> tuple[DigestDraft, DeliveryMode]:
        if not analysis.flagged_skus:
            return build_deterministic_draft(analysis), DeliveryMode.DETERMINISTIC

        system_prompt = await asyncio.to_thread(_load_prompt_text, self._prompts_dir, "system.md")
        user_template = await asyncio.to_thread(_load_prompt_text, self._prompts_dir, "user.md")
        user_prompt = user_template.format(
            report_date=analysis.report_date.isoformat(),
            total_skus=analysis.total_skus,
            flagged_count=len(analysis.flagged_skus),
            total_revenue=f"{analysis.total_revenue:.0f}",
            total_ad_spend=f"{analysis.total_ad_spend:.0f}",
            overall_drr=f"{analysis.overall_drr_percent:.1f}",
            signals_json=_serialize_signals(analysis),
        )

        raw_content = await self._request_completion(system_prompt, user_prompt)
        try:
            draft = DigestDraft.model_validate_json(raw_content)
            validate_draft_grounding(draft, analysis)
        except (ValidationError, LlmGuardrailError) as exc:
            logger.warning(
                "LLM output failed grounding check for store %s (%s); using deterministic fallback",
                analysis.store_name,
                exc,
            )
            return build_deterministic_draft(analysis), DeliveryMode.FALLBACK_AFTER_GUARDRAIL

        return draft, DeliveryMode.LLM

    async def _request_completion(self, system_prompt: str, user_prompt: str) -> str:
        payload = {
            "model": self._model,
            "temperature": 0.2,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        for attempt in range(1, self._max_retries + 1):
            try:
                response = await self._client.post(self._endpoint, json=payload, headers=headers)
            except httpx.HTTPError as exc:
                if attempt == self._max_retries:
                    msg = f"LLM HTTP request failed after {self._max_retries} attempts: {exc}"
                    raise LlmClientError(msg) from exc
                await asyncio.sleep(BASE_RETRY_DELAY_SEC * (2 ** (attempt - 1)))
                continue

            if response.status_code in RETRYABLE_STATUS_CODES and attempt < self._max_retries:
                await asyncio.sleep(BASE_RETRY_DELAY_SEC * (2 ** (attempt - 1)))
                continue

            if response.status_code >= HTTP_ERROR_THRESHOLD:
                msg = f"LLM API returned HTTP {response.status_code}: {response.text[:300]}"
                raise LlmClientError(msg)

            return self._extract_content(response.text)

        msg = "LLM request exhausted retries without a response"
        raise LlmClientError(msg)

    @staticmethod
    def _extract_content(raw_body: str) -> str:
        try:
            parsed = _ChatCompletionResponse.model_validate_json(raw_body)
        except ValidationError as exc:
            msg = f"Malformed LLM response envelope: {exc}"
            raise LlmClientError(msg) from exc
        if not parsed.choices:
            msg = "LLM returned empty choices list"
            raise LlmClientError(msg)
        return parsed.choices[0].message.content
