"""Tests for CSV ingestion boundary validation."""

from pathlib import Path

import pytest

from marketplace_digest.domain.errors import CsvIngestionError
from marketplace_digest.infrastructure.csv_loader import CsvSalesLoader, discover_csv_files


async def test_loads_sample_dataset_and_hashes() -> None:
    loader = CsvSalesLoader()
    records, payload_hash = await loader.load(Path("data/marketplace_sales.csv"))
    assert len(records) == 42
    assert len(payload_hash) == 64
    assert records[0].sku == "LAMP-01"


async def test_rejects_missing_columns(tmp_path: Path) -> None:
    bad_csv = tmp_path / "broken.csv"
    bad_csv.write_text("date,sku,name\n2026-10-08,A-1,Test\n", encoding="utf-8")
    loader = CsvSalesLoader()
    with pytest.raises(CsvIngestionError, match="missing required columns"):
        await loader.load(bad_csv)


async def test_rejects_negative_revenue(tmp_path: Path) -> None:
    bad_csv = tmp_path / "neg.csv"
    bad_csv.write_text(
        "date,sku,name,orders,revenue,ad_spend,stock\n2026-10-08,A-1,Test,1,-100,10,5\n",
        encoding="utf-8",
    )
    loader = CsvSalesLoader()
    with pytest.raises(CsvIngestionError, match="schema validation failed"):
        await loader.load(bad_csv)


def test_discover_csv_files_in_directory() -> None:
    found = discover_csv_files(Path("data"))
    assert found == (Path("data/marketplace_sales.csv"),)
