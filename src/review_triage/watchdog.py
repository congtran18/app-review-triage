"""Staleness check for the scheduled ingest. Runs in its own GitHub Actions workflow every 3 hours.

It fails when an allowlisted app has no successful run within MAX_AGE, or has never had one. GitHub emails the
repository owner when a workflow run fails. So a schedule that GitHub delayed or dropped shows up as a failed check,
and does not stay silent. The ingest runs every 6 hours, and MAX_AGE leaves room for GitHub's delays (ADR-13)."""

import asyncio
import logging
import os
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta

from review_triage.api import Settings
from review_triage.app.apps import AppRef
from review_triage.infra.d1_rest import RestDatabase
from review_triage.infra.http import httpx_post
from review_triage.infra.llm import Post

EXIT_OK = 0
EXIT_STALE = 1
EXIT_CONFIG = 2
MAX_AGE = timedelta(hours=14)
REQUIRED = ("APPS", "CF_ACCOUNT_ID", "CF_D1_DATABASE_ID", "CF_API_TOKEN")
_LOG = logging.getLogger("review_triage")


async def last_successful_runs(db: RestDatabase) -> dict[tuple[str, str], str]:
    result = await db.prepare(
        "SELECT app_id, country, MAX(started_at) AS last FROM runs WHERE status = 'ok' GROUP BY app_id, country"
    ).all()
    return {(row["app_id"], row["country"]): row["last"] for row in result["results"]}


def _parse_utc(stamp: str) -> datetime:
    # The pipeline writes UTC with a trailing Z. A stamp without a zone is treated as UTC, not as local time.
    parsed = datetime.fromisoformat(stamp)
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def stale_apps(apps: list[AppRef], last_ok: Mapping[tuple[str, str], str], now: datetime) -> list[str]:
    stale: list[str] = []
    for ref in apps:
        last = last_ok.get((ref.app_id, ref.country))
        if last is None or now - _parse_utc(last) > MAX_AGE:
            stale.append(f"{ref.app_id}:{ref.country}")
    return stale


def main(env: Mapping[str, str], *, rest_post: Post = httpx_post, now: datetime | None = None) -> int:
    missing = [name for name in REQUIRED if not env.get(name)]
    if missing:
        _LOG.error("watchdog not started, missing settings: %s", ", ".join(missing))
        return EXIT_CONFIG
    try:
        settings = Settings.from_env(env)
    except ValueError as exc:
        _LOG.error("watchdog not started: %s", exc)
        return EXIT_CONFIG
    if not settings.apps:
        _LOG.error("watchdog not started: APPS lists no app")
        return EXIT_CONFIG

    db = RestDatabase(env["CF_ACCOUNT_ID"], env["CF_D1_DATABASE_ID"], env["CF_API_TOKEN"], rest_post)
    last_ok = asyncio.run(last_successful_runs(db))
    stale = stale_apps(settings.apps, last_ok, now or datetime.now(UTC))
    hours = int(MAX_AGE.total_seconds() // 3600)
    if stale:
        _LOG.error("no successful ingest run within %d hours for: %s", hours, ", ".join(stale))
        return EXIT_STALE
    _LOG.info("all %d app(s) ingested within %d hours", len(settings.apps), hours)
    return EXIT_OK


if __name__ == "__main__":  # pragma: no cover - the process entry point; main() carries the logic and its tests
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    raise SystemExit(main(os.environ))
