"""Deterministic business rules engine for marketplace anomaly detection."""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Final

from marketplace_digest.domain import (
    SalesRecord,
    Severity,
    Signal,
    SignalKind,
    SkuAnalysis,
    StoreAnalysis,
)

CRITICAL_DRR_MULTIPLIER: Final[float] = 1.4
CRITICAL_STOCK_DAYS: Final[float] = 3.0
CRITICAL_DROP_PERCENT: Final[float] = 45.0
PERCENT_SCALE: Final[float] = 100.0
MIN_HISTORY_FOR_DELTA: Final[int] = 2


@dataclass(frozen=True)
class _SkuMetrics:
    drr: float | None
    days_of_supply: float | None
    rev_change: float | None


@dataclass(frozen=True)
class AnalysisRules:
    """Configurable thresholds for flagging SKU anomalies."""

    max_drr_percent: float = 15.0
    min_days_of_supply: float = 7.0
    revenue_drop_percent: float = 25.0
    min_orders_for_drop_check: int = 5


def _calc_drr(ad_spend: Decimal, revenue: Decimal) -> float | None:
    if revenue <= Decimal(0):
        return None
    return round(float(ad_spend / revenue) * PERCENT_SCALE, 1)


def _calc_days_of_supply(stock: int, avg_daily_orders: float) -> float | None:
    if avg_daily_orders <= 0.0:
        return None
    return round(stock / avg_daily_orders, 1)


def _calc_revenue_change(latest: SalesRecord, previous: SalesRecord | None) -> float | None:
    if previous is None or previous.revenue <= Decimal(0):
        return None
    delta = (latest.revenue - previous.revenue) / previous.revenue
    return round(float(delta) * PERCENT_SCALE, 1)


def _detect_signals(
    latest: SalesRecord,
    previous: SalesRecord | None,
    metrics: _SkuMetrics,
    rules: AnalysisRules,
) -> tuple[Signal, ...]:
    signals: list[Signal] = []

    if latest.orders == 0 and latest.ad_spend > Decimal(0):
        signals.append(
            Signal(
                kind=SignalKind.ZERO_SALES_WITH_ADS,
                severity=Severity.HIGH,
                metric_label="Заказы при активной рекламе",
                current_value=f"0 заказов, расход {latest.ad_spend:.0f} ₽",
                threshold_label="> 0 заказов при расходе > 0 ₽",
            ),
        )

    if metrics.drr is not None and metrics.drr > rules.max_drr_percent:
        severity = (
            Severity.HIGH
            if metrics.drr >= rules.max_drr_percent * CRITICAL_DRR_MULTIPLIER
            else Severity.MEDIUM
        )
        signals.append(
            Signal(
                kind=SignalKind.HIGH_DRR,
                severity=severity,
                metric_label="ДРР (доля рекламы в выручке)",
                current_value=f"{metrics.drr:.1f}%",
                threshold_label=f"≤ {rules.max_drr_percent:.0f}%",
            ),
        )

    if metrics.days_of_supply is not None and metrics.days_of_supply < rules.min_days_of_supply:
        severity = (
            Severity.HIGH if metrics.days_of_supply <= CRITICAL_STOCK_DAYS else Severity.MEDIUM
        )
        signals.append(
            Signal(
                kind=SignalKind.LOW_STOCK,
                severity=severity,
                metric_label="Запас остатков",
                current_value=f"{metrics.days_of_supply:.1f} дн. ({latest.stock} шт.)",
                threshold_label=f"≥ {rules.min_days_of_supply:.0f} дн.",
            ),
        )

    if (
        previous is not None
        and previous.orders >= rules.min_orders_for_drop_check
        and metrics.rev_change is not None
        and metrics.rev_change <= -rules.revenue_drop_percent
        and latest.orders > 0
    ):
        severity = (
            Severity.HIGH if metrics.rev_change <= -CRITICAL_DROP_PERCENT else Severity.MEDIUM
        )
        signals.append(
            Signal(
                kind=SignalKind.REVENUE_DROP,
                severity=severity,
                metric_label="Просадка выручки день-к-дню",
                current_value=(
                    f"{metrics.rev_change:.1f}% "
                    f"({latest.revenue:.0f} ₽ vs {previous.revenue:.0f} ₽)"
                ),
                threshold_label=f"не хуже -{rules.revenue_drop_percent:.0f}%",
            ),
        )

    return tuple(signals)


def _analyze_sku_history(
    history: Sequence[SalesRecord],
    rules: AnalysisRules,
) -> SkuAnalysis:
    ordered = sorted(history, key=lambda rec: rec.report_date)
    latest = ordered[-1]
    previous = ordered[-2] if len(ordered) >= MIN_HISTORY_FOR_DELTA else None
    avg_orders = round(sum(rec.orders for rec in ordered) / len(ordered), 2)
    metrics = _SkuMetrics(
        drr=_calc_drr(latest.ad_spend, latest.revenue),
        days_of_supply=_calc_days_of_supply(latest.stock, avg_orders),
        rev_change=_calc_revenue_change(latest, previous),
    )
    signals = _detect_signals(
        latest=latest,
        previous=previous,
        metrics=metrics,
        rules=rules,
    )
    return SkuAnalysis(
        sku=latest.sku,
        name=latest.name,
        report_date=latest.report_date,
        orders=latest.orders,
        revenue=latest.revenue,
        ad_spend=latest.ad_spend,
        stock=latest.stock,
        drr_percent=metrics.drr,
        avg_daily_orders=avg_orders,
        days_of_supply=metrics.days_of_supply,
        revenue_change_percent=metrics.rev_change,
        signals=signals,
    )


def analyze_store(
    store_name: str,
    records: Sequence[SalesRecord],
    rules: AnalysisRules,
) -> StoreAnalysis:
    """Compute per-SKU metrics and anomalies on the latest date in the dataset."""
    latest_date = max(rec.report_date for rec in records)
    by_sku: dict[str, list[SalesRecord]] = defaultdict(list)
    for rec in records:
        by_sku[rec.sku].append(rec)

    analyses = [
        _analyze_sku_history(sku_records, rules)
        for sku_records in by_sku.values()
        if any(rec.report_date == latest_date for rec in sku_records)
    ]

    flagged = sorted(
        (item for item in analyses if item.is_flagged),
        key=lambda item: (
            0 if item.max_severity is Severity.HIGH else 1,
            -len(item.signals),
            item.sku,
        ),
    )
    healthy = sorted((item for item in analyses if not item.is_flagged), key=lambda item: item.sku)

    total_revenue = sum((item.revenue for item in analyses), Decimal(0))
    total_ad_spend = sum((item.ad_spend for item in analyses), Decimal(0))
    overall_drr = _calc_drr(total_ad_spend, total_revenue) or 0.0

    return StoreAnalysis(
        store_name=store_name,
        report_date=latest_date,
        total_skus=len(analyses),
        total_revenue=total_revenue,
        total_ad_spend=total_ad_spend,
        overall_drr_percent=overall_drr,
        flagged_skus=tuple(flagged),
        healthy_skus=tuple(healthy),
    )
