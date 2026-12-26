"""Typed domain models for marketplace sales, anomaly signals, and digests."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel, Field


class SignalKind(StrEnum):
    """Deterministic business anomaly categories."""

    HIGH_DRR = "high_drr"
    LOW_STOCK = "low_stock"
    REVENUE_DROP = "revenue_drop"
    ZERO_SALES_WITH_ADS = "zero_sales_with_ads"


class Severity(StrEnum):
    """Action priority for the store manager."""

    HIGH = "high"
    MEDIUM = "medium"


class DeliveryMode(StrEnum):
    """How the final digest was synthesized."""

    LLM = "llm"
    DETERMINISTIC = "deterministic"
    FALLBACK_AFTER_GUARDRAIL = "fallback_after_guardrail"


class SalesRecord(BaseModel):
    """Validated row from the daily marketplace CSV."""

    report_date: date
    sku: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=200)
    orders: int = Field(ge=0)
    revenue: Decimal = Field(ge=Decimal(0))
    ad_spend: Decimal = Field(ge=Decimal(0))
    stock: int = Field(ge=0)


@dataclass(frozen=True)
class Signal:
    """Single deterministic anomaly detected for an SKU."""

    kind: SignalKind
    severity: Severity
    metric_label: str
    current_value: str
    threshold_label: str


@dataclass(frozen=True)
class SkuAnalysis:
    """Computed daily metrics and detected signals for one SKU."""

    sku: str
    name: str
    report_date: date
    orders: int
    revenue: Decimal
    ad_spend: Decimal
    stock: int
    drr_percent: float | None
    avg_daily_orders: float
    days_of_supply: float | None
    revenue_change_percent: float | None
    signals: tuple[Signal, ...]

    @property
    def is_flagged(self) -> bool:
        return bool(self.signals)

    @property
    def max_severity(self) -> Severity:
        if any(sig.severity is Severity.HIGH for sig in self.signals):
            return Severity.HIGH
        return Severity.MEDIUM


@dataclass(frozen=True)
class StoreAnalysis:
    """Aggregated analysis for one store CSV on the latest available date."""

    store_name: str
    report_date: date
    total_skus: int
    total_revenue: Decimal
    total_ad_spend: Decimal
    overall_drr_percent: float
    flagged_skus: tuple[SkuAnalysis, ...]
    healthy_skus: tuple[SkuAnalysis, ...]


class DigestItem(BaseModel):
    """Structured recommendation for one problematic SKU."""

    sku: str = Field(min_length=1, max_length=64)
    priority: Severity
    problem: str = Field(min_length=1, max_length=400)
    action: str = Field(min_length=1, max_length=400)


class DigestDraft(BaseModel):
    """Structured digest returned by LLM or deterministic renderer."""

    headline: str = Field(min_length=1, max_length=200)
    items: list[DigestItem]
    healthy_note: str = Field(min_length=1, max_length=300)


@dataclass(frozen=True)
class DigestResult:
    """Final output of the pipeline for a single store."""

    store_name: str
    report_date: date
    payload_hash: str
    mode: DeliveryMode
    rendered_html: str
    flagged_count: int
    skipped_duplicate: bool
