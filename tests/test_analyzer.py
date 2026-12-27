"""Tests for deterministic anomaly detection rules."""

from pathlib import Path

from marketplace_digest.domain.analyzer import AnalysisThresholds, analyze_store
from marketplace_digest.domain.models import AnomalyKind, Severity
from marketplace_digest.infrastructure.csv_loader import CsvSalesLoader


async def test_sample_dataset_detects_exact_7_flagged_and_7_healthy() -> None:
    loader = CsvSalesLoader()
    records, _ = await loader.load(Path("data/marketplace_sales.csv"))
    analysis = analyze_store("home_goods", records, AnalysisThresholds())

    assert analysis.total_skus == 14
    assert len(analysis.flagged_skus) == 7
    assert analysis.healthy_skus_count == 7

    by_sku = {report.sku: report for report in analysis.flagged_skus}
    assert {a.kind for a in by_sku["KETTLE-13"].anomalies} == {
        AnomalyKind.ZERO_SALES_WITH_ADS,
        AnomalyKind.REVENUE_DROP,
    }
    assert by_sku["KETTLE-13"].max_severity is Severity.HIGH

    plaid_kinds = {a.kind for a in by_sku["PLAID-04"].anomalies}
    assert plaid_kinds == {AnomalyKind.HIGH_DRR, AnomalyKind.LOW_STOCK, AnomalyKind.REVENUE_DROP}

    assert {a.kind for a in by_sku["ORGANIZER-09"].anomalies} == {AnomalyKind.LOW_STOCK}
    assert by_sku["ORGANIZER-09"].max_severity is Severity.HIGH

    assert {a.kind for a in by_sku["MIRROR-10"].anomalies} == {AnomalyKind.HIGH_DRR}
    assert by_sku["MIRROR-10"].max_severity is Severity.MEDIUM
