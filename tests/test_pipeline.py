"""End-to-end async pipeline tests including SQLite idempotency."""

from pathlib import Path

from marketplace_digest.analyzer import AnalysisRules
from marketplace_digest.domain import DeliveryMode
from marketplace_digest.llm import DeterministicSynthesizer
from marketplace_digest.pipeline import DigestPipeline
from marketplace_digest.storage import DigestStore
from marketplace_digest.telegram import ConsoleNotifier


async def test_pipeline_delivers_once_and_skips_duplicate(tmp_path: Path) -> None:
    db_path = tmp_path / "state.sqlite3"
    notifier = ConsoleNotifier()
    pipeline = DigestPipeline(
        rules=AnalysisRules(),
        synthesizer=DeterministicSynthesizer(),
        notifier=notifier,
        store=DigestStore(db_path),
        max_concurrency=4,
    )

    first_run = await pipeline.process_batch(
        [Path("data/marketplace_sales.csv")],
        timeout_sec=10.0,
    )
    assert len(first_run) == 1
    assert first_run[0].skipped_duplicate is False
    assert first_run[0].mode is DeliveryMode.DETERMINISTIC
    assert first_run[0].flagged_count == 7
    assert len(notifier.sent_messages) == 1
    assert "KETTLE-13" in notifier.sent_messages[0]
    assert "PLAID-04" in notifier.sent_messages[0]

    # Second run on identical CSV must be skipped by idempotency key
    second_run = await pipeline.process_batch(
        [Path("data/marketplace_sales.csv")],
        timeout_sec=10.0,
    )
    assert second_run[0].skipped_duplicate is True
    assert len(notifier.sent_messages) == 1
