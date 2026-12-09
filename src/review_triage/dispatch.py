"""Starts a scheduled GitHub Actions workflow from a Cloudflare Cron Trigger (ADR-18).

GitHub's own `schedule` event is best-effort: it can be delayed under load, and queued runs can be dropped. A Cron
Trigger on Cloudflare runs on separate infrastructure, so it does not share that queue. The Cron Trigger calls the
workflow_dispatch endpoint, which needs a token. The token is a fine-grained PAT that can only run workflows in this
one repository (Actions: write). It lives in the Worker as the secret GITHUB_DISPATCH_TOKEN, and nowhere else.

The transport is injected (the same `Post` shape as the model and D1 adapters), so the logic runs in tests without
a network and without the Workers runtime."""

import asyncio
import json
from typing import Any

from review_triage.infra.llm import Post, Sleep

REPO = "congtran18/app-review-triage"
REF = "main"
GITHUB_API = "https://api.github.com"
# One cron expression per workflow. wrangler.toml [triggers] must list exactly these keys (tests/test_config_sync.py).
CRON_TO_WORKFLOW: dict[str, str] = {
    "23 */6 * * *": "ingest.yml",
    "41 */6 * * *": "watchdog.yml",
}
# Only transient answers retry. A 401 or 404 means the token or the repo name is wrong, and retrying cannot fix that.
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
BACKOFF_S = (2.0, 4.0)


class DispatchError(RuntimeError):
    """GitHub refused the dispatch or could not be reached. The message holds the status only, never the token."""


def workflow_for_cron(cron: str) -> str | None:
    return CRON_TO_WORKFLOW.get(cron)


def build_dispatch(workflow: str, token: str) -> tuple[str, dict[str, str], str]:
    url = f"{GITHUB_API}/repos/{REPO}/actions/workflows/{workflow}/dispatches"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "Content-Type": "application/json",
        # GitHub's API rejects requests without a User-Agent.
        "User-Agent": "app-review-triage-cron",
    }
    return url, headers, json.dumps({"ref": REF})


async def dispatch(workflow: str, token: str, post: Post, sleep: Sleep = asyncio.sleep) -> None:
    """Returns when GitHub answers 204, which means the run is queued. Raises DispatchError otherwise."""
    url, headers, body = build_dispatch(workflow, token)
    last = len(BACKOFF_S)
    attempt = 0
    while True:
        try:
            status, _ = await post(url, headers, body)
        except Exception as exc:
            if attempt == last:
                raise DispatchError(f"dispatch of {workflow} could not reach GitHub: {type(exc).__name__}") from exc
        else:
            if status == 204:
                return
            if not (status in RETRY_STATUSES and attempt < last):
                raise DispatchError(f"GitHub refused the dispatch of {workflow}: HTTP {status}")
        await sleep(BACKOFF_S[attempt])
        attempt += 1


async def dispatch_for_cron(cron: str, token: str | None, post: Post, sleep: Sleep = asyncio.sleep) -> dict[str, Any]:
    """The scheduled handler's logic. Returns what it did, so the caller can log one line."""
    workflow = workflow_for_cron(cron)
    if workflow is None:
        return {"cron": cron, "action": "ignored, no workflow is mapped to this cron"}
    if not token:
        raise DispatchError("GITHUB_DISPATCH_TOKEN is not set on the Worker, so the scheduled run cannot start")
    await dispatch(workflow, token, post, sleep)
    return {"cron": cron, "action": "dispatched", "workflow": workflow}
