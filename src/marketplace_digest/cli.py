"""CLI entrypoint for marketplace-digest."""

import argparse
import asyncio
import logging
import sys
from collections.abc import Sequence
from pathlib import Path

import httpx

from marketplace_digest.analyzer import AnalysisRules
from marketplace_digest.config import Settings
from marketplace_digest.errors import DigestError
from marketplace_digest.ingestion import discover_csv_files
from marketplace_digest.llm import (
    DeterministicSynthesizer,
    DigestSynthesizer,
    LlmConfig,
    OpenAICompatibleSynthesizer,
)
from marketplace_digest.pipeline import DigestPipeline
from marketplace_digest.storage import DigestStore
from marketplace_digest.telegram import ConsoleNotifier, Notifier, TelegramNotifier

logger = logging.getLogger(__name__)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="marketplace-digest",
        description="Analyze marketplace CSV sales/ads and deliver a morning Telegram digest.",
    )
    parser.add_argument(
        "--input",
        type=Path,
        default=Path("data/marketplace_sales.csv"),
        help="Path to a CSV file or a directory with CSV files.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print formatted Telegram message to stdout without sending or saving state.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Re-send digest even if the same date + CSV hash was already delivered.",
    )
    return parser


def _build_synthesizer(settings: Settings, client: httpx.AsyncClient) -> DigestSynthesizer:
    if settings.llm_api_key is None or not settings.llm_api_key.get_secret_value().strip():
        return DeterministicSynthesizer()
    config = LlmConfig(
        api_key=settings.llm_api_key.get_secret_value(),
        base_url=settings.llm_base_url,
        model=settings.llm_model,
        prompts_dir=settings.prompts_dir,
        max_retries=settings.http_max_retries,
    )
    return OpenAICompatibleSynthesizer(client=client, config=config)


def _build_notifier(
    settings: Settings,
    client: httpx.AsyncClient,
    *,
    dry_run: bool,
) -> Notifier:
    if dry_run:
        return ConsoleNotifier()
    raw_token = (
        settings.telegram_bot_token.get_secret_value() if settings.telegram_bot_token else ""
    )
    token = raw_token.strip()
    chat_id = settings.telegram_chat_id.strip() if settings.telegram_chat_id else ""
    if not token or not chat_id:
        msg = "TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID must be set (or pass --dry-run)."
        raise DigestError(msg)
    return TelegramNotifier(
        client=client,
        bot_token=token,
        chat_id=chat_id,
        max_retries=settings.http_max_retries,
    )


async def _run_async(args: argparse.Namespace) -> int:
    settings = Settings()
    csv_files = discover_csv_files(args.input)
    timeout = httpx.Timeout(
        connect=settings.http_connect_timeout_sec,
        read=settings.http_read_timeout_sec,
        write=settings.http_connect_timeout_sec,
        pool=settings.http_connect_timeout_sec,
    )
    limits = httpx.Limits(
        max_connections=settings.max_concurrency * 2,
        max_keepalive_connections=settings.max_concurrency,
    )

    async with httpx.AsyncClient(timeout=timeout, limits=limits) as client:
        synthesizer = _build_synthesizer(settings, client)
        notifier = _build_notifier(settings, client, dry_run=args.dry_run)
        store = DigestStore(settings.sqlite_db_path)
        rules = AnalysisRules(
            max_drr_percent=settings.rule_max_drr_percent,
            min_days_of_supply=settings.rule_min_days_of_supply,
            revenue_drop_percent=settings.rule_revenue_drop_percent,
            min_orders_for_drop_check=settings.rule_min_orders_for_drop_check,
        )
        pipeline = DigestPipeline(
            rules=rules,
            synthesizer=synthesizer,
            notifier=notifier,
            store=store,
            max_concurrency=settings.max_concurrency,
        )
        results = await pipeline.process_batch(
            csv_files,
            timeout_sec=settings.pipeline_timeout_sec,
            force=args.force or args.dry_run,
            record_state=not args.dry_run,
        )

    for res in results:
        if res.skipped_duplicate:
            sys.stdout.write(f"[skipped duplicate] {res.store_name} ({res.report_date})\n")
        elif args.dry_run:
            sys.stdout.write(f"{res.rendered_html}\n\n[mode={res.mode.value}]\n")
    return 0


def main(argv: Sequence[str] | None = None) -> None:
    """Parse CLI args and run the async pipeline."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    args = _build_parser().parse_args(argv)
    try:
        exit_code = asyncio.run(_run_async(args))
    except DigestError as exc:
        logger.error("Pipeline failed: %s", exc)
        sys.exit(1)
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
