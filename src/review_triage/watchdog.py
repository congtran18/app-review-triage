"""Freshness check for the scheduled ingest. Runs in its own GitHub Actions workflow every 6 hours.

Two checks per allowlisted app, and either one failing fails the run:
1. The job check: a successful ingest run within MAX_AGE, or never. A schedule that GitHub dropped fails here.
2. The data check: a review in the table newer than REVIEW_MAX_AGE, or none. A feed that stopped updating fails here,
   even when every job run is green. Without this check, a silent feed looks healthy.

GitHub emails the repository owner when a workflow run fails, so both kinds of failure reach the owner
(ADR-13, ADR-14)."""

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
# The ingest runs every 6 hours. 14 hours leaves room for GitHub's delays.
MAX_AGE = timedelta(hours=14)
# The app gets about 90 reviews a day. A 48-hour quiet period is abnormal for it. A low-volume app needs a larger value.
REVIEW_MAX_AGE = timedelta(hours=48)
REQUIRED = ("APPS", "CF_ACCOUNT_ID", "CF_D1_DATABASE_ID", "CF_API_TOKEN")
_LOG = logging.getLogger("review_triage")


async def last_successful_runs(db: RestDatabase) -> dict[tuple[str, str], str]:
    result = await db.prepare(
        "SELECT app_id, country, MAX(started_at) AS last FROM runs WHERE status = 'ok' GROUP BY app_id, country"
    ).all()
    return {(row["app_id"], row["country"]): row["last"] for row in result["results"]}


async def newest_reviews(db: RestDatabase) -> dict[tuple[str, str], str]:
    result = await db.prepare(
        "SELECT app_id, country, MAX(updated_at) AS newest FROM reviews GROUP BY app_id, country"
    ).all()
    return {(row["app_id"], row["country"]): row["newest"] for row in result["results"]}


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


def stale_reviews(apps: list[AppRef], newest: Mapping[tuple[str, str], str], now: datetime) -> list[str]:
    stale: list[str] = []
    for ref in apps:
        latest = newest.get((ref.app_id, ref.country))
        if latest is None or now - _parse_utc(latest) > REVIEW_MAX_AGE:
            stale.append(f"{ref.app_id}:{ref.country}")
    return stale


async def _load(db: RestDatabase) -> tuple[dict[tuple[str, str], str], dict[tuple[str, str], str]]:
    return await last_successful_runs(db), await newest_reviews(db)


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
    last_ok, newest = asyncio.run(_load(db))
    at = now or datetime.now(UTC)
    stale_runs = stale_apps(settings.apps, last_ok, at)
    stale_data = stale_reviews(settings.apps, newest, at)
    run_hours = int(MAX_AGE.total_seconds() // 3600)
    review_hours = int(REVIEW_MAX_AGE.total_seconds() // 3600)
    if stale_runs:
        _LOG.error("no successful ingest run within %d hours for: %s", run_hours, ", ".join(stale_runs))
    if stale_data:
        _LOG.error("no review newer than %d hours for: %s", review_hours, ", ".join(stale_data))
    if stale_runs or stale_data:
        return EXIT_STALE
    _LOG.info(
        "all %d app(s): ingest run within %d h, newest review within %d h",
        len(settings.apps),
        run_hours,
        review_hours,
    )
    return EXIT_OK


if __name__ == "__main__":  # pragma: no cover - the process entry point; main() carries the logic and its tests
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    raise SystemExit(main(os.environ))
