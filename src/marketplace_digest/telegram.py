"""Telegram HTML rendering and async Bot API delivery."""

import asyncio
import html
import logging
from typing import Final, Protocol

import httpx

from marketplace_digest.domain import DigestDraft, Severity, StoreAnalysis
from marketplace_digest.errors import TelegramDeliveryError

logger = logging.getLogger(__name__)

TELEGRAM_API_BASE: Final[str] = "https://api.telegram.org"
RETRYABLE_STATUS_CODES: Final[frozenset[int]] = frozenset({429, 500, 502, 503, 504})
HTTP_ERROR_THRESHOLD: Final[int] = 400
BASE_RETRY_DELAY_SEC: Final[float] = 1.0


class Notifier(Protocol):
    """Contract for delivering formatted digests."""

    async def send(self, html_message: str) -> None:
        """Deliver a single HTML-formatted message."""


def render_telegram_html(analysis: StoreAnalysis, draft: DigestDraft) -> str:
    """Format a validated digest draft into a compact Telegram HTML message."""
    sku_names = {item.sku: item.name for item in (*analysis.flagged_skus, *analysis.healthy_skus)}
    lines = [
        f"<b>📊 Утренняя сводка · {html.escape(analysis.store_name)}</b> "
        f"({analysis.report_date.strftime('%d.%m.%Y')})",
        f"Выручка: <b>{analysis.total_revenue:,.0f} ₽</b> · "
        f"Реклама: <b>{analysis.total_ad_spend:,.0f} ₽</b> · "
        f"ДРР: <b>{analysis.overall_drr_percent:.1f}%</b>".replace(",", " "),
        "",
        html.escape(draft.headline),
    ]

    if draft.items:
        lines.append("")
        for item in draft.items:
            badge = "🔴" if item.priority is Severity.HIGH else "🟡"
            title = sku_names.get(item.sku, item.sku)
            lines.append(
                f"{badge} <b>{html.escape(item.sku)}</b> — {html.escape(title)}\n"
                f"   • <i>Проблема:</i> {html.escape(item.problem)}\n"
                f"   • <i>Что сделать:</i> {html.escape(item.action)}",
            )

    lines.extend(["", f"✅ {html.escape(draft.healthy_note)}"])
    return "\n".join(lines)


class ConsoleNotifier:
    """Dry-run notifier that logs message delivery without calling Telegram."""

    def __init__(self) -> None:
        self.sent_messages: list[str] = []

    async def send(self, html_message: str) -> None:
        self.sent_messages.append(html_message)


class TelegramNotifier:
    """Async Telegram Bot API client with retries on transient failures."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        bot_token: str,
        chat_id: str,
        max_retries: int = 3,
    ) -> None:
        self._client = client
        self._url = f"{TELEGRAM_API_BASE}/bot{bot_token}/sendMessage"
        self._chat_id = chat_id
        self._max_retries = max_retries

    async def send(self, html_message: str) -> None:
        payload = {
            "chat_id": self._chat_id,
            "text": html_message,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        for attempt in range(1, self._max_retries + 1):
            try:
                response = await self._client.post(self._url, json=payload)
            except httpx.HTTPError as exc:
                if attempt == self._max_retries:
                    msg = f"Telegram delivery failed after {self._max_retries} attempts: {exc}"
                    raise TelegramDeliveryError(msg) from exc
                await asyncio.sleep(BASE_RETRY_DELAY_SEC * (2 ** (attempt - 1)))
                continue

            if response.status_code in RETRYABLE_STATUS_CODES and attempt < self._max_retries:
                await asyncio.sleep(BASE_RETRY_DELAY_SEC * (2 ** (attempt - 1)))
                continue

            if response.status_code >= HTTP_ERROR_THRESHOLD:
                msg = f"Telegram API returned HTTP {response.status_code}: {response.text[:300]}"
                raise TelegramDeliveryError(msg)
            return

        msg = "Telegram delivery exhausted retries"
        raise TelegramDeliveryError(msg)
