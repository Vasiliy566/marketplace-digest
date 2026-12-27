"""Tests for LLM grounding guardrails and deterministic fallback."""

from pathlib import Path

import pytest

from marketplace_digest.domain.analyzer import AnalysisThresholds, analyze_store
from marketplace_digest.domain.errors import GuardrailViolationError
from marketplace_digest.domain.guardrails import (
    build_deterministic_draft,
    render_telegram_html,
    validate_draft_grounding,
)
from marketplace_digest.domain.models import DigestActionItem, DigestDraft, Severity
from marketplace_digest.infrastructure.csv_loader import CsvSalesLoader


async def test_guardrail_accepts_exact_sku_match() -> None:
    loader = CsvSalesLoader()
    records, _ = await loader.load(Path("data/marketplace_sales.csv"))
    analysis = analyze_store("home_goods", records, AnalysisThresholds())
    draft = build_deterministic_draft(analysis)

    validate_draft_grounding(draft, analysis)
    html = render_telegram_html(analysis, draft)
    assert "KETTLE-13" in html
    assert "PLAID-04" in html


async def test_guardrail_rejects_hallucinated_sku() -> None:
    loader = CsvSalesLoader()
    records, _ = await loader.load(Path("data/marketplace_sales.csv"))
    analysis = analyze_store("home_goods", records, AnalysisThresholds())
    draft = build_deterministic_draft(analysis)

    fake_item = DigestActionItem(
        sku="GHOST-99",
        severity=Severity.HIGH,
        headline="GHOST-99 — Придуманный товар",
        issue="Выдуманная аномалия",
        next_step="Ничего",
    )
    hallucinated = DigestDraft(
        summary_line=draft.summary_line,
        items=(*draft.items, fake_item),
        healthy_note=draft.healthy_note,
    )

    with pytest.raises(GuardrailViolationError, match="GHOST-99"):
        validate_draft_grounding(hallucinated, analysis)


async def test_guardrail_rejects_missing_flagged_sku() -> None:
    loader = CsvSalesLoader()
    records, _ = await loader.load(Path("data/marketplace_sales.csv"))
    analysis = analyze_store("home_goods", records, AnalysisThresholds())
    draft = build_deterministic_draft(analysis)

    truncated = DigestDraft(
        summary_line=draft.summary_line,
        items=draft.items[:-1],
        healthy_note=draft.healthy_note,
    )

    with pytest.raises(GuardrailViolationError, match="omitted flagged SKUs"):
        validate_draft_grounding(truncated, analysis)
