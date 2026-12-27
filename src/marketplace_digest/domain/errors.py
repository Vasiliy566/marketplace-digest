"""Typed domain and boundary exception hierarchy."""


class DigestError(Exception):
    """Base error for all marketplace digest failures."""


class CsvIngestionError(DigestError):
    """Raised when input CSV is missing, malformed, or fails schema validation."""


class PromptLoadError(DigestError):
    """Raised when prompt templates cannot be fetched from Langfuse or disk."""


class LlmSynthesisError(DigestError):
    """Raised when LLM API call fails or returns invalid structured output."""


class GuardrailViolationError(DigestError):
    """Raised when LLM output contradicts deterministic facts (hallucinated/dropped SKU)."""


class StorageError(DigestError):
    """Raised on PostgreSQL idempotency store failures."""


class DeliveryError(DigestError):
    """Raised when Telegram Bot API delivery fails after retries."""
