"""Async Telegram Bot API notifier with retries + stdout dry-run notifier."""

import asyncio
import logging
from typing import Final

import httpx

from marketplace_digest.domain.errors import DeliveryError

logger = logging.getLogger(__name__)

RETRYABLE_STATUS_CODES: Final[frozenset[int]] = frozenset({429, 500, 502, 503, 504})
HTTP_ERROR_THRESHOLD: Final[int] = 400
DEFAULT_MAX_RETRIES: Final[int] = 3
BASE_BACKOFF_S: Final[float] = 0.8


class TelegramNotifier:
    """NotifierPort sending HTML digests via Telegram Bot API."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        bot_token: str,
        chat_id: str,
        *,
        max_retries: int = DEFAULT_MAX_RETRIES,
    ) -> None:
        self._client = client
        self._bot_token = bot_token
        self._chat_id = chat_id
        self._max_retries = max_retries

    async def send(self, message_html: str) -> None:
        url = f"https://api.telegram.org/bot{self._bot_token}/sendMessage"
        payload = {
            "chat_id": self._chat_id,
            "text": message_html,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        last_error: Exception | None = None
        for attempt in range(1, self._max_retries + 1):
            try:
                response = await self._client.post(url, json=payload)
            except httpx.HTTPError as exc:
                last_error = exc
                logger.warning("Telegram HTTP error attempt %d: %s", attempt, exc)
            else:
                if response.status_code not in RETRYABLE_STATUS_CODES:
                    if response.status_code >= HTTP_ERROR_THRESHOLD:
                        msg = f"Telegram API HTTP {response.status_code}: {response.text[:300]}"
                        raise DeliveryError(msg)
                    return
                logger.warning(
                    "Telegram transient HTTP %d attempt %d", response.status_code, attempt
                )

            if attempt < self._max_retries:
                await asyncio.sleep(BASE_BACKOFF_S * (2 ** (attempt - 1)))

        msg = f"Telegram delivery failed after {self._max_retries} attempts: {last_error}"
        raise DeliveryError(msg)


class ConsoleNotifier:
    """NotifierPort printing HTML digest to stdout for local --dry-run."""

    async def send(self, message_html: str) -> None:
        print(message_html)
