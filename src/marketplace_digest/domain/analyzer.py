"""Pure deterministic O(N) anomaly detector (zero LLM tokens, exact Decimal arithmetic)."""

from collections import defaultdict
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Final

from marketplace_digest.domain.models import (
    Anomaly,
    AnomalyKind,
    SalesRecord,
    Severity,
    SkuReport,
    StoreAnalysis,
)

HUNDRED: Final[Decimal] = Decimal(100)
CRITICAL_DRR_MULTIPLIER: Final[Decimal] = Decimal("1.5")
CRITICAL_STOCK_DAYS: Final[Decimal] = Decimal("3.0")
CRITICAL_REVENUE_DROP_PCT: Final[Decimal] = Decimal("40.0")
MIN_HISTORY_FOR_DELTA: Final[int] = 2
QUANT_TENTHS: Final[Decimal] = Decimal("0.1")


@dataclass(frozen=True, slots=True)
class AnalysisThresholds:
    """Configurable business thresholds for anomaly detection."""

    drr_pct: Decimal = Decimal("15.0")
    low_stock_days: Decimal = Decimal("7.0")
    revenue_drop_pct: Decimal = Decimal("25.0")


@dataclass(frozen=True, slots=True)
class _SkuMetrics:
    """Pre-computed deterministic metrics for one SKU on the report date."""

    latest: SalesRecord
    previous: SalesRecord | None
    drr_pct: Decimal | None
    days_of_stock: Decimal | None
    revenue_delta_pct: Decimal | None


def _quantize(value: Decimal) -> Decimal:
    return value.quantize(QUANT_TENTHS, rounding=ROUND_HALF_UP)


def _compute_drr(ad_spend: Decimal, revenue: Decimal) -> Decimal | None:
    if revenue <= Decimal(0):
        return None
    return _quantize((ad_spend / revenue) * HUNDRED)


def _compute_days_of_stock(stock: int, history: list[SalesRecord]) -> Decimal | None:
    total_orders = sum(record.orders for record in history)
    if total_orders <= 0:
        return None
    avg_daily_orders = Decimal(total_orders) / Decimal(len(history))
    return _quantize(Decimal(stock) / avg_daily_orders)


def _compute_revenue_delta(
    latest: SalesRecord,
    previous: SalesRecord | None,
) -> Decimal | None:
    if previous is None or previous.revenue <= Decimal(0):
        return None
    delta = ((latest.revenue - previous.revenue) / previous.revenue) * HUNDRED
    return _quantize(delta)


def _detect_anomalies(
    metrics: _SkuMetrics,
    thresholds: AnalysisThresholds,
) -> tuple[Anomaly, ...]:
    found: list[Anomaly] = []
    latest = metrics.latest

    if latest.ad_spend > Decimal(0) and latest.orders == 0:
        found.append(
            Anomaly(
                kind=AnomalyKind.ZERO_SALES_WITH_ADS,
                severity=Severity.HIGH,
                metric_label="Заказы при активной рекламе",
                observed_value=f"0 заказов, расход {latest.ad_spend:.0f} ₽",
                recommended_action=(
                    "Срочно поставить рекламу на паузу и проверить карточку "
                    "(наличие, цену, отзывы, блокировки)."
                ),
            )
        )

    if metrics.drr_pct is not None and metrics.drr_pct > thresholds.drr_pct:
        severity = (
            Severity.HIGH
            if metrics.drr_pct >= thresholds.drr_pct * CRITICAL_DRR_MULTIPLIER
            else Severity.MEDIUM
        )
        found.append(
            Anomaly(
                kind=AnomalyKind.HIGH_DRR,
                severity=severity,
                metric_label="ДРР (доля рекламы в выручке)",
                observed_value=f"{metrics.drr_pct:.1f}%",
                recommended_action=(
                    "Снизить ставки / отключить неэффективные ключи в рекламе, "
                    "проверить конверсию карточки."
                ),
            )
        )

    if metrics.days_of_stock is not None and metrics.days_of_stock < thresholds.low_stock_days:
        severity = (
            Severity.HIGH if metrics.days_of_stock <= CRITICAL_STOCK_DAYS else Severity.MEDIUM
        )
        found.append(
            Anomaly(
                kind=AnomalyKind.LOW_STOCK,
                severity=severity,
                metric_label="Запас остатков",
                observed_value=f"{metrics.days_of_stock:.1f} дн. ({latest.stock} шт.)",
                recommended_action=(
                    "Запланировать допоставку сегодня и при необходимости "
                    "притормозить рекламу до пополнения."
                ),
            )
        )

    if (
        metrics.revenue_delta_pct is not None
        and metrics.revenue_delta_pct <= -thresholds.revenue_drop_pct
        and metrics.previous is not None
    ):
        severity = (
            Severity.HIGH
            if metrics.revenue_delta_pct <= -CRITICAL_REVENUE_DROP_PCT
            else Severity.MEDIUM
        )
        found.append(
            Anomaly(
                kind=AnomalyKind.REVENUE_DROP,
                severity=severity,
                metric_label="Просадка выручки день-к-дню",
                observed_value=(
                    f"{metrics.revenue_delta_pct:.1f}% "
                    f"({latest.revenue:.0f} ₽ vs {metrics.previous.revenue:.0f} ₽)"
                ),
                recommended_action=(
                    "Проверить позиции в выдаче, цены конкурентов и свежие отзывы — "
                    "выяснить причину просадки."
                ),
            )
        )

    return tuple(found)


def analyze_store(
    store_name: str,
    records: tuple[SalesRecord, ...],
    thresholds: AnalysisThresholds,
) -> StoreAnalysis:
    """Compute exact per-SKU metrics and deterministic anomalies for the latest date."""
    latest_date = max(record.report_date for record in records)
    by_sku: dict[str, list[SalesRecord]] = defaultdict(list)
    for record in records:
        by_sku[record.sku].append(record)

    flagged: list[SkuReport] = []
    healthy_count = 0
    total_revenue = Decimal(0)
    total_ad_spend = Decimal(0)

    for sku in sorted(by_sku):
        history = sorted(by_sku[sku], key=lambda item: item.report_date)
        latest = history[-1]
        if latest.report_date != latest_date:
            continue

        total_revenue += latest.revenue
        total_ad_spend += latest.ad_spend
        previous = history[-2] if len(history) >= MIN_HISTORY_FOR_DELTA else None

        metrics = _SkuMetrics(
            latest=latest,
            previous=previous,
            drr_pct=_compute_drr(latest.ad_spend, latest.revenue),
            days_of_stock=_compute_days_of_stock(latest.stock, history),
            revenue_delta_pct=_compute_revenue_delta(latest, previous),
        )
        anomalies = _detect_anomalies(metrics, thresholds)

        if anomalies:
            flagged.append(
                SkuReport(
                    sku=latest.sku,
                    name=latest.name,
                    revenue_today=latest.revenue,
                    ad_spend_today=latest.ad_spend,
                    orders_today=latest.orders,
                    stock_today=latest.stock,
                    drr_pct=metrics.drr_pct,
                    days_of_stock=metrics.days_of_stock,
                    revenue_delta_pct=metrics.revenue_delta_pct,
                    anomalies=anomalies,
                )
            )
        else:
            healthy_count += 1

    flagged.sort(
        key=lambda item: (
            0 if item.max_severity is Severity.HIGH else 1,
            -len(item.anomalies),
            item.sku,
        )
    )

    return StoreAnalysis(
        store_name=store_name,
        report_date=latest_date,
        total_skus=len(flagged) + healthy_count,
        total_revenue=total_revenue,
        total_ad_spend=total_ad_spend,
        overall_drr_pct=_compute_drr(total_ad_spend, total_revenue),
        flagged_skus=tuple(flagged),
        healthy_skus_count=healthy_count,
    )
