"""Domain exceptions for the marketplace digest pipeline."""


class DigestError(Exception):
    """Base error for all pipeline failures."""


class CsvIngestionError(DigestError):
    """Raised when input CSV cannot be read or fails schema validation."""


class PromptLoadError(DigestError):
    """Raised when prompt templates are missing or unreadable."""


class LlmClientError(DigestError):
    """Raised when the LLM API fails or returns an invalid payload."""


class LlmGuardrailError(DigestError):
    """Raised when LLM output violates factual grounding constraints."""


class StorageError(DigestError):
    """Raised when SQLite state operations fail."""


class TelegramDeliveryError(DigestError):
    """Raised when Telegram Bot API rejects or fails message delivery."""
