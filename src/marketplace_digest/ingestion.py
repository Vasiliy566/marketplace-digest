"""Async CSV ingestion with strict Pydantic row validation."""

import asyncio
import csv
from collections.abc import Sequence
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Final

from pydantic import ValidationError

from marketplace_digest.domain import SalesRecord
from marketplace_digest.errors import CsvIngestionError

REQUIRED_COLUMNS: Final[frozenset[str]] = frozenset(
    {"date", "sku", "name", "orders", "revenue", "ad_spend", "stock"},
)


def _parse_decimal(raw: str, field_name: str, row_num: int) -> Decimal:
    cleaned = raw.strip().replace(" ", "").replace(",", ".")
    try:
        return Decimal(cleaned)
    except InvalidOperation as exc:
        msg = f"Row {row_num}: invalid decimal for '{field_name}': {raw!r}"
        raise CsvIngestionError(msg) from exc


def _parse_int(raw: str, field_name: str, row_num: int) -> int:
    cleaned = raw.strip().replace(" ", "")
    try:
        return int(cleaned)
    except ValueError as exc:
        msg = f"Row {row_num}: invalid integer for '{field_name}': {raw!r}"
        raise CsvIngestionError(msg) from exc


def _parse_date(raw: str, row_num: int) -> date:
    cleaned = raw.strip()
    try:
        return date.fromisoformat(cleaned)
    except ValueError as exc:
        msg = f"Row {row_num}: invalid ISO date '{cleaned}' (expected YYYY-MM-DD)"
        raise CsvIngestionError(msg) from exc


def _parse_row(row: dict[str, str | None], row_num: int) -> SalesRecord:
    raw_values: dict[str, str] = {key: row[key] or "" for key in REQUIRED_COLUMNS}
    try:
        return SalesRecord(
            report_date=_parse_date(raw_values["date"], row_num),
            sku=raw_values["sku"].strip(),
            name=raw_values["name"].strip(),
            orders=_parse_int(raw_values["orders"], "orders", row_num),
            revenue=_parse_decimal(raw_values["revenue"], "revenue", row_num),
            ad_spend=_parse_decimal(raw_values["ad_spend"], "ad_spend", row_num),
            stock=_parse_int(raw_values["stock"], "stock", row_num),
        )
    except ValidationError as exc:
        msg = f"Row {row_num}: schema validation failed: {exc}"
        raise CsvIngestionError(msg) from exc


def _read_csv_sync(csv_path: Path) -> tuple[SalesRecord, ...]:
    if not csv_path.is_file():
        msg = f"CSV file not found: {csv_path}"
        raise CsvIngestionError(msg)

    try:
        with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            headers = set(reader.fieldnames or [])
            missing = REQUIRED_COLUMNS - headers
            if missing:
                msg = f"CSV missing required columns: {sorted(missing)}"
                raise CsvIngestionError(msg)
            records = tuple(
                _parse_row(row, row_num=index) for index, row in enumerate(reader, start=2)
            )
    except OSError as exc:
        msg = f"Failed to read CSV file {csv_path}: {exc}"
        raise CsvIngestionError(msg) from exc

    if not records:
        msg = f"CSV file contains no data rows: {csv_path}"
        raise CsvIngestionError(msg)

    return records


async def load_sales_csv(csv_path: Path) -> tuple[SalesRecord, ...]:
    """Read and validate marketplace sales records without blocking the event loop."""
    return await asyncio.to_thread(_read_csv_sync, csv_path)


def discover_csv_files(input_path: Path) -> Sequence[Path]:
    """Resolve either a single CSV file or all CSV files inside a directory."""
    if input_path.is_file():
        return (input_path,)
    if input_path.is_dir():
        files = tuple(sorted(input_path.glob("*.csv")))
        if not files:
            msg = f"No CSV files found in directory: {input_path}"
            raise CsvIngestionError(msg)
        return files
    msg = f"Input path does not exist: {input_path}"
    raise CsvIngestionError(msg)
