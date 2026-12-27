"""CLI entrypoint and Clean Architecture Composition Root."""

import argparse
import asyncio
import logging
import sys
from pathlib import Path

import httpx

from marketplace_digest.application.ports import (
    DigestStorePort,
    LlmSynthesizerPort,
    NotifierPort,
    PromptProviderPort,
    TraceRecorderPort,
)
from marketplace_digest.application.use_cases import (
    BatchDigestOrchestrator,
    DigestDependencies,
    RunStoreDigestUseCase,
)
from marketplace_digest.domain.errors import DigestError
from marketplace_digest.infrastructure.config import Settings
from marketplace_digest.infrastructure.csv_loader import CsvSalesLoader, discover_csv_files
from marketplace_digest.infrastructure.langfuse import (
    FilePromptProvider,
    LangfuseConfig,
    LangfusePromptProvider,
    LangfuseTraceRecorder,
    NoopTraceRecorder,
)
from marketplace_digest.infrastructure.llm_openai import LlmConfig, OpenAICompatibleSynthesizer
from marketplace_digest.infrastructure.postgres_store import (
    InMemoryDigestStore,
    PostgresConfig,
    PostgresDigestStore,
)
from marketplace_digest.infrastructure.telegram import ConsoleNotifier, TelegramNotifier

logger = logging.getLogger(__name__)


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="marketplace-digest",
        description="Async marketplace morning digest assistant (Clean Architecture).",
    )
    parser.add_argument(
        "--input",
        type=Path,
        required=True,
        help="Path to a single store CSV file or a directory with *.csv files.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print digest to stdout instead of sending to Telegram.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Bypass PostgreSQL idempotency check and re-send.",
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=("DEBUG", "INFO", "WARNING", "ERROR"),
        help="Structured logging verbosity.",
    )
    return parser.parse_args(argv)


def _build_http_client(settings: Settings) -> httpx.AsyncClient:
    limits = httpx.Limits(
        max_connections=settings.max_concurrency * 2,
        max_keepalive_connections=settings.max_concurrency,
    )
    timeout = httpx.Timeout(
        connect=settings.http_connect_timeout_s,
        read=settings.http_read_timeout_s,
        write=settings.http_connect_timeout_s,
        pool=settings.http_connect_timeout_s,
    )
    return httpx.AsyncClient(limits=limits, timeout=timeout)


def _build_langfuse_adapters(
    settings: Settings,
    http_client: httpx.AsyncClient,
) -> tuple[PromptProviderPort, TraceRecorderPort]:
    file_provider = FilePromptProvider(settings.prompts_dir)
    if settings.langfuse_public_key and settings.langfuse_secret_key is not None:
        lf_config = LangfuseConfig(
            host=settings.langfuse_host,
            public_key=settings.langfuse_public_key,
            secret_key=settings.langfuse_secret_key.get_secret_value(),
            label=settings.langfuse_prompt_label,
        )
        return (
            LangfusePromptProvider(http_client, lf_config, fallback=file_provider),
            LangfuseTraceRecorder(http_client, lf_config),
        )
    return file_provider, NoopTraceRecorder()


def _build_notifier(
    settings: Settings,
    http_client: httpx.AsyncClient,
    *,
    dry_run: bool,
) -> NotifierPort:
    if dry_run:
        return ConsoleNotifier()
    if settings.telegram_bot_token is None or not settings.telegram_chat_id:
        msg = "TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are required without --dry-run"
        raise DigestError(msg)
    return TelegramNotifier(
        client=http_client,
        bot_token=settings.telegram_bot_token.get_secret_value(),
        chat_id=settings.telegram_chat_id,
    )


async def _run_async(args: argparse.Namespace) -> int:
    settings = Settings()
    csv_paths = discover_csv_files(args.input)

    pg_store: PostgresDigestStore | None = None
    store: DigestStorePort
    if settings.postgres_dsn is not None:
        pg_store = await PostgresDigestStore.connect(
            PostgresConfig(
                dsn=settings.postgres_dsn.get_secret_value(),
                min_size=settings.postgres_pool_min_size,
                max_size=settings.postgres_pool_max_size,
            )
        )
        store = pg_store
    elif args.dry_run:
        store = InMemoryDigestStore()
    else:
        msg = "POSTGRES_DSN is required for non-dry-run execution"
        raise DigestError(msg)

    try:
        async with _build_http_client(settings) as http_client:
            prompt_provider, tracer = _build_langfuse_adapters(settings, http_client)
            notifier = _build_notifier(settings, http_client, dry_run=args.dry_run)

            synthesizer: LlmSynthesizerPort | None = None
            if settings.llm_api_key is not None:
                synthesizer = OpenAICompatibleSynthesizer(
                    client=http_client,
                    config=LlmConfig(
                        base_url=settings.llm_base_url,
                        api_key=settings.llm_api_key.get_secret_value(),
                        model=settings.llm_model,
                    ),
                )

            deps = DigestDependencies(
                loader=CsvSalesLoader(),
                store=store,
                prompt_provider=prompt_provider,
                notifier=notifier,
                tracer=tracer,
                synthesizer=synthesizer,
                thresholds=settings.to_thresholds(),
            )
            orchestrator = BatchDigestOrchestrator(
                use_case=RunStoreDigestUseCase(deps),
                max_concurrency=settings.max_concurrency,
                timeout_s=settings.pipeline_timeout_s,
            )
            results = await orchestrator.run_batch(csv_paths, force=args.force)
    finally:
        if pg_store is not None:
            await pg_store.close()

    if args.dry_run:
        for res in results:
            print(
                f"\n[mode={res.mode.value} prompt={res.prompt_source.value}:{res.prompt_version}]"
            )
    return 0


def main(argv: list[str] | None = None) -> None:
    """CLI entrypoint."""
    args = _parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    try:
        code = asyncio.run(_run_async(args))
    except DigestError:
        logger.exception("Digest run failed")
        sys.exit(1)
    sys.exit(code)


if __name__ == "__main__":
    main()
