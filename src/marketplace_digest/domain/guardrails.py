"""Domain guardrails verifying LLM drafts against deterministic facts + HTML renderer."""

from html import escape

from marketplace_digest.domain.errors import GuardrailViolationError
from marketplace_digest.domain.models import (
    DigestActionItem,
    DigestDraft,
    Severity,
    StoreAnalysis,
)


def validate_draft_grounding(draft: DigestDraft, analysis: StoreAnalysis) -> None:
    """Reject LLM drafts that hallucinate, duplicate, or omit any flagged SKU."""
    expected_skus = {item.sku for item in analysis.flagged_skus}
    actual_skus = [item.sku for item in draft.items]

    if len(actual_skus) != len(set(actual_skus)):
        msg = f"LLM draft contains duplicate SKUs: {actual_skus}"
        raise GuardrailViolationError(msg)

    actual_set = set(actual_skus)
    hallucinated = actual_set - expected_skus
    if hallucinated:
        msg = f"LLM hallucinated unflagged SKUs: {sorted(hallucinated)}"
        raise GuardrailViolationError(msg)

    missing = expected_skus - actual_set
    if missing:
        msg = f"LLM omitted flagged SKUs: {sorted(missing)}"
        raise GuardrailViolationError(msg)


def build_deterministic_draft(analysis: StoreAnalysis) -> DigestDraft:
    """Zero-hallucination fallback draft constructed purely from deterministic facts."""
    drr_text = f"{analysis.overall_drr_pct:.1f}%" if analysis.overall_drr_pct is not None else "n/a"

    if not analysis.flagged_skus:
        return DigestDraft(
            summary_line=(
                f"Все {analysis.total_skus} SKU в норме. "
                f"Выручка {analysis.total_revenue:.0f} ₽, ДРР {drr_text}."
            ),
            items=(),
            healthy_note="Критичных отклонений по рекламе, остаткам и выручке нет.",
        )

    high_count = sum(1 for item in analysis.flagged_skus if item.max_severity is Severity.HIGH)
    summary_line = (
        f"Требуют внимания {len(analysis.flagged_skus)} из {analysis.total_skus} SKU "
        f"(срочных: {high_count}), общий ДРР {drr_text}."
    )

    items = tuple(
        DigestActionItem(
            sku=report.sku,
            severity=report.max_severity or Severity.MEDIUM,
            headline=f"{report.sku} — {report.name}",
            issue="; ".join(
                f"{anomaly.metric_label}: {anomaly.observed_value}" for anomaly in report.anomalies
            ),
            next_step=" ".join(anomaly.recommended_action for anomaly in report.anomalies),
        )
        for report in analysis.flagged_skus
    )

    healthy_note = (
        f"Остальные {analysis.healthy_skus_count} SKU в норме — без аномалий по ДРР и остаткам."
        if analysis.healthy_skus_count > 0
        else "Все активные SKU требуют проверки сегодня."
    )
    return DigestDraft(summary_line=summary_line, items=items, healthy_note=healthy_note)


def render_telegram_html(analysis: StoreAnalysis, draft: DigestDraft) -> str:
    """Render a compact, scannable Telegram HTML message safe against injection."""
    drr_text = f"{analysis.overall_drr_pct:.1f}%" if analysis.overall_drr_pct is not None else "n/a"
    revenue_fmt = f"{analysis.total_revenue:,.0f}".replace(",", " ")
    ads_fmt = f"{analysis.total_ad_spend:,.0f}".replace(",", " ")

    lines = [
        (
            f"<b>📊 Утренняя сводка · {escape(analysis.store_name)}</b> "
            f"({analysis.report_date.strftime('%d.%m.%Y')})"
        ),
        f"Выручка: <b>{revenue_fmt} ₽</b> · Реклама: <b>{ads_fmt} ₽</b> · ДРР: <b>{drr_text}</b>",
        "",
        escape(draft.summary_line),
    ]

    if draft.items:
        lines.append("")
        for item in draft.items:
            badge = "🔴" if item.severity is Severity.HIGH else "🟡"
            lines.append(f"{badge} <b>{escape(item.headline)}</b>")
            lines.append(f"   • <i>Проблема:</i> {escape(item.issue)}")
            lines.append(f"   • <i>Что сделать:</i> {escape(item.next_step)}")

    lines.append("")
    lines.append(f"✅ {escape(draft.healthy_note)}")
    return "\n".join(lines)
