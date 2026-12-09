"""Scheduled ingest for GitHub Actions. Runs the pipeline for every app in APPS against the D1 database.

Why this runs outside the Worker: Apple's feed refuses the Worker (ADR-11) but answers GitHub Actions runners.
The job writes to the same D1 database through the REST API (infra/d1_rest.py). The Worker keeps serving the page
and the digest.

Each app runs on its own. An app that fails is logged by its error type, and the rest still run (ADR-2). The exit code
is 1 when any app failed, so the Actions run turns red. A missing or malformed setting exits 2 before anything runs."""

import asyncio
import logging
import os
from collections.abc import Mapping

from review_triage.app.pipeline import Deps, Target, run_pipeline
from review_triage.infra.d1_rest import RestDatabase
from review_triage.infra.http import httpx_fetch, httpx_post
from review_triage.infra.llm import Complete, Post, gemini_complete
from review_triage.infra.store import D1Store, ReviewStore
from review_triage.ingest.rss import Fetch
from review_triage.settings import Settings

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_CONFIG = 2
# Every setting this job needs. Missing one means the job would run against nothing, so it refuses to start.
REQUIRED = ("APPS", "GEMINI_API_KEY", "GEMINI_MODEL", "CF_ACCOUNT_ID", "CF_D1_DATABASE_ID", "CF_API_TOKEN")
_LOG = logging.getLogger("review_triage")


async def run_all(settings: Settings, store: ReviewStore, fetch: Fetch, complete: Complete) -> list[str]:
    """Runs each app in turn. Returns the apps that failed, as 'appId:country'."""
    failed: list[str] = []
    for ref in settings.apps:
        try:
            await run_pipeline(Target(ref.app_id, ref.country), Deps(store, fetch, complete), settings.limits)
        except Exception as exc:
            # The type name only. Error text can echo request data. The other apps still run.
            _LOG.error("ingest failed for app %s (%s): %s", ref.app_id, ref.country, type(exc).__name__)
            failed.append(f"{ref.app_id}:{ref.country}")
    return failed


def main(
    env: Mapping[str, str],
    *,
    rest_post: Post = httpx_post,
    fetch: Fetch = httpx_fetch,
    model_post: Post = httpx_post,
) -> int:
    """The three transports are parameters so tests can run the whole job without a network."""
    missing = [name for name in REQUIRED if not env.get(name)]
    if missing:
        # Names only. The values are secrets or ids, and they never reach the log.
        _LOG.error("ingest not started, missing settings: %s", ", ".join(missing))
        return EXIT_CONFIG
    try:
        settings = Settings.from_env(env)
    except ValueError as exc:
        _LOG.error("ingest not started: %s", exc)
        return EXIT_CONFIG
    if not settings.apps:
        _LOG.error("ingest not started: APPS lists no app")
        return EXIT_CONFIG

    db = RestDatabase(env["CF_ACCOUNT_ID"], env["CF_D1_DATABASE_ID"], env["CF_API_TOKEN"], rest_post)
    complete = gemini_complete(env["GEMINI_API_KEY"], env["GEMINI_MODEL"], model_post)
    failed = asyncio.run(run_all(settings, D1Store(db), fetch, complete))
    if failed:
        _LOG.error("ingest finished with failed apps: %s", ", ".join(failed))
        return EXIT_FAILED
    return EXIT_OK


if __name__ == "__main__":  # pragma: no cover - the process entry point; main() carries the logic and its tests
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    raise SystemExit(main(os.environ))
