"""Tests for deterministic anomaly detection rules."""

from pathlib import Path

from marketplace_digest.analyzer import AnalysisRules, analyze_store
from marketplace_digest.domain import SignalKind
from marketplace_digest.ingestion import load_sales_csv


async def test_sample_dataset_detects_expected_anomalies() -> None:
    records = await load_sales_csv(Path("data/marketplace_sales.csv"))
    analysis = analyze_store("home_shop", records, AnalysisRules())

    flagged = {item.sku: {sig.kind for sig in item.signals} for item in analysis.flagged_skus}
    healthy = {item.sku for item in analysis.healthy_skus}

    assert analysis.total_skus == 14
    assert SignalKind.ZERO_SALES_WITH_ADS in flagged["KETTLE-13"]
    assert SignalKind.HIGH_DRR in flagged["MUG-12"]
    assert SignalKind.LOW_STOCK in flagged["MUG-12"]
    assert SignalKind.HIGH_DRR in flagged["PLAID-04"]
    assert SignalKind.REVENUE_DROP in flagged["PLAID-04"]
    assert SignalKind.LOW_STOCK in flagged["PLAID-04"]
    assert SignalKind.LOW_STOCK in flagged["PILLOW-05"]
    assert SignalKind.LOW_STOCK in flagged["ORGANIZER-09"]
    assert SignalKind.HIGH_DRR in flagged["MIRROR-10"]
    assert SignalKind.LOW_STOCK in flagged["LAMP-01"]

    # Healthy SKUs must not trigger false positives
    for sku in ("TOWEL-03", "CANDLE-06", "VASE-07", "SHEET-08", "MAT-11", "FRAME-14", "APRON-15"):
        assert sku in healthy
        assert sku not in flagged
