"""Async CSV loader adapter with Pydantic boundary validation and SHA-256 hashing."""

import asyncio
import csv
import hashlib
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Final

from pydantic import ValidationError

from marketplace_digest.domain.errors import CsvIngestionError
from marketplace_digest.domain.models import SalesRecord

REQUIRED_COLUMNS: Final[frozenset[str]] = frozenset(
    {"date", "sku", "name", "orders", "revenue", "ad_spend", "stock"}
)


def _parse_decimal(raw: str, field_name: str, row_num: int) -> Decimal:
    cleaned = raw.strip().replace(",", ".").replace(" ", "")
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


def _read_csv_sync(csv_path: Path) -> tuple[tuple[SalesRecord, ...], str]:
    if not csv_path.is_file():
        msg = f"CSV file not found: {csv_path}"
        raise CsvIngestionError(msg)

    try:
        raw_bytes = csv_path.read_bytes()
        payload_hash = hashlib.sha256(raw_bytes).hexdigest()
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

    return records, payload_hash


class CsvSalesLoader:
    """SalesLoaderPort adapter offloading blocking disk I/O to worker thread."""

    async def load(self, source: Path) -> tuple[tuple[SalesRecord, ...], str]:
        return await asyncio.to_thread(_read_csv_sync, source)


def discover_csv_files(input_path: Path) -> tuple[Path, ...]:
    """Resolve either a single CSV file or all *.csv files in a directory."""
    if input_path.is_file():
        return (input_path,)
    if input_path.is_dir():
        found = tuple(sorted(input_path.glob("*.csv")))
        if not found:
            msg = f"No CSV files found in directory: {input_path}"
            raise CsvIngestionError(msg)
        return found
    msg = f"Input path does not exist: {input_path}"
    raise CsvIngestionError(msg)
