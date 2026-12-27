"""Pure domain value objects and Pydantic v2 models."""

from datetime import date
from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class Severity(StrEnum):
    """Anomaly urgency level for manager prioritization."""

    HIGH = "high"
    MEDIUM = "medium"


class AnomalyKind(StrEnum):
    """Deterministic anomaly categories."""

    ZERO_SALES_WITH_ADS = "zero_sales_with_ads"
    HIGH_DRR = "high_drr"
    LOW_STOCK = "low_stock"
    REVENUE_DROP = "revenue_drop"


class DigestMode(StrEnum):
    """Indicates whether digest text came from LLM or deterministic fallback."""

    LLM = "llm"
    DETERMINISTIC = "deterministic"


class PromptSource(StrEnum):
    """Where prompt templates were loaded from."""

    LANGFUSE = "langfuse"
    LOCAL_FILE = "local_file"


class PromptBundle(BaseModel):
    """Resolved system and user prompts with provenance metadata."""

    model_config = ConfigDict(frozen=True)

    system_prompt: str = Field(min_length=1)
    user_template: str = Field(min_length=1)
    source: PromptSource
    version: str = Field(min_length=1)


class SalesRecord(BaseModel):
    """Single SKU daily snapshot validated at CSV ingestion boundary."""

    model_config = ConfigDict(frozen=True)

    report_date: date
    sku: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=200)
    orders: int = Field(ge=0)
    revenue: Decimal = Field(ge=Decimal(0))
    ad_spend: Decimal = Field(ge=Decimal(0))
    stock: int = Field(ge=0)


class Anomaly(BaseModel):
    """Single deterministic anomaly detected for a SKU."""

    model_config = ConfigDict(frozen=True)

    kind: AnomalyKind
    severity: Severity
    metric_label: str
    observed_value: str
    recommended_action: str


class SkuReport(BaseModel):
    """Aggregated deterministic metrics and detected anomalies for one SKU."""

    model_config = ConfigDict(frozen=True)

    sku: str
    name: str
    revenue_today: Decimal
    ad_spend_today: Decimal
    orders_today: int
    stock_today: int
    drr_pct: Decimal | None
    days_of_stock: Decimal | None
    revenue_delta_pct: Decimal | None
    anomalies: tuple[Anomaly, ...]

    @property
    def max_severity(self) -> Severity | None:
        if any(a.severity is Severity.HIGH for a in self.anomalies):
            return Severity.HIGH
        if self.anomalies:
            return Severity.MEDIUM
        return None


class StoreAnalysis(BaseModel):
    """Complete deterministic analysis of one store for the latest report date."""

    model_config = ConfigDict(frozen=True)

    store_name: str
    report_date: date
    total_skus: int
    total_revenue: Decimal
    total_ad_spend: Decimal
    overall_drr_pct: Decimal | None
    flagged_skus: tuple[SkuReport, ...]
    healthy_skus_count: int


class DigestActionItem(BaseModel):
    """Single SKU action line produced by LLM or deterministic fallback."""

    model_config = ConfigDict(frozen=True)

    sku: str = Field(min_length=1)
    severity: Severity
    headline: str = Field(min_length=1, max_length=240)
    issue: str = Field(min_length=1, max_length=300)
    next_step: str = Field(min_length=1, max_length=300)


class DigestDraft(BaseModel):
    """Structured digest draft returned by LLM and verified by domain guardrails."""

    model_config = ConfigDict(frozen=True)

    summary_line: str = Field(min_length=1, max_length=300)
    items: tuple[DigestActionItem, ...]
    healthy_note: str = Field(min_length=1, max_length=240)


class DigestResult(BaseModel):
    """Final rendered digest ready for delivery and idempotent persistence."""

    model_config = ConfigDict(frozen=True)

    store_name: str
    report_date: date
    payload_hash: str
    mode: DigestMode
    prompt_source: PromptSource
    prompt_version: str
    flagged_count: int
    message_html: str
    skipped_duplicate: bool = False
