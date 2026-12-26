"""Tests for async CSV ingestion and validation."""

from pathlib import Path

import pytest

from marketplace_digest.errors import CsvIngestionError
from marketplace_digest.ingestion import discover_csv_files, load_sales_csv


async def test_load_sample_csv() -> None:
    records = await load_sales_csv(Path("data/marketplace_sales.csv"))
    assert len(records) == 42
    assert len({rec.sku for rec in records}) == 14


async def test_missing_columns_raises(tmp_path: Path) -> None:
    bad_csv = tmp_path / "broken.csv"
    bad_csv.write_text("date,sku,orders\n2026-10-08,LAMP-01,10\n", encoding="utf-8")
    with pytest.raises(CsvIngestionError, match="missing required columns"):
        await load_sales_csv(bad_csv)


async def test_negative_stock_raises(tmp_path: Path) -> None:
    bad_csv = tmp_path / "neg.csv"
    bad_csv.write_text(
        "date,sku,name,orders,revenue,ad_spend,stock\n2026-10-08,LAMP-01,Лампа,10,1000,100,-5\n",
        encoding="utf-8",
    )
    with pytest.raises(CsvIngestionError, match="schema validation failed"):
        await load_sales_csv(bad_csv)


def test_discover_csv_files_in_dir(tmp_path: Path) -> None:
    first = tmp_path / "a.csv"
    second = tmp_path / "b.csv"
    first.write_text("x", encoding="utf-8")
    second.write_text("x", encoding="utf-8")
    assert list(discover_csv_files(tmp_path)) == [first, second]
