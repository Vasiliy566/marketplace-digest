"""Tests for LLM factual grounding guardrails and fallback behavior."""

import json
from pathlib import Path

import httpx
import pytest

from marketplace_digest.analyzer import AnalysisRules, analyze_store
from marketplace_digest.domain import DeliveryMode, DigestDraft, DigestItem, Severity
from marketplace_digest.errors import LlmGuardrailError
from marketplace_digest.ingestion import load_sales_csv
from marketplace_digest.llm import (
    LlmConfig,
    OpenAICompatibleSynthesizer,
    validate_draft_grounding,
)


async def test_guardrail_rejects_hallucinated_sku() -> None:
    records = await load_sales_csv(Path("data/marketplace_sales.csv"))
    analysis = analyze_store("home_shop", records, AnalysisRules())

    bad_draft = DigestDraft(
        headline="Тест",
        items=[
            DigestItem(
                sku="FAKE-999",
                priority=Severity.HIGH,
                problem="Выдуманная проблема",
                action="Выдуманное действие",
            ),
        ],
        healthy_note="Ок",
    )
    with pytest.raises(LlmGuardrailError, match="unexpected SKUs"):
        validate_draft_grounding(bad_draft, analysis)


async def test_guardrail_rejects_dropped_sku() -> None:
    records = await load_sales_csv(Path("data/marketplace_sales.csv"))
    analysis = analyze_store("home_shop", records, AnalysisRules())
    only_first = analysis.flagged_skus[0]

    incomplete_draft = DigestDraft(
        headline="Тест",
        items=[
            DigestItem(
                sku=only_first.sku,
                priority=Severity.HIGH,
                problem="Проблема",
                action="Действие",
            ),
        ],
        healthy_note="Ок",
    )
    with pytest.raises(LlmGuardrailError, match="dropped flagged SKUs"):
        validate_draft_grounding(incomplete_draft, analysis)


async def test_openai_synthesizer_falls_back_on_hallucination() -> None:
    records = await load_sales_csv(Path("data/marketplace_sales.csv"))
    analysis = analyze_store("home_shop", records, AnalysisRules())

    hallucinated_json = json.dumps(
        {
            "headline": "Сводка",
            "items": [
                {
                    "sku": "GHOST-00",
                    "priority": "high",
                    "problem": "Нет в данных",
                    "action": "Ничего",
                },
            ],
            "healthy_note": "Ок",
        },
        ensure_ascii=False,
    )

    def _mock_handler(_request: httpx.Request) -> httpx.Response:
        body = {"choices": [{"message": {"content": hallucinated_json}}]}
        return httpx.Response(status_code=200, json=body)

    transport = httpx.MockTransport(_mock_handler)
    async with httpx.AsyncClient(transport=transport) as client:
        synth = OpenAICompatibleSynthesizer(
            client=client,
            config=LlmConfig(
                api_key="test-key",
                base_url="https://api.example.com/v1",
                model="gpt-4o-mini",
                prompts_dir=Path("prompts"),
            ),
        )
        draft, mode = await synth.synthesize(analysis)

    assert mode is DeliveryMode.FALLBACK_AFTER_GUARDRAIL
    assert {item.sku for item in draft.items} == {item.sku for item in analysis.flagged_skus}
