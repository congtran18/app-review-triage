"""One run for one app: fetch, store new reviews, classify a bounded batch, build a verified digest, record the run.

Dependencies travel in a `Deps` value and the target in a `Target` value, so the flow runs in tests without a
network. A run is written to the run log as 'running' before any work starts, then marked 'ok' or 'error'.
A run the platform kills (for example at the CPU limit) cannot reach the error branch, so it stays 'running'.
That leftover row is the signal."""

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from ..config import LIMITS, Limits
from ..domain.classify import build_classify_messages, parse_classification
from ..domain.digest import build_digest_messages, parse_digest, verify_digest
from ..infra.llm import Complete, ModelConfigError
from ..infra.store import ReviewStore
from ..ingest.appinfo import fetch_app_info
from ..ingest.rss import Fetch, Pacing, fetch_all_reviews

# Stop classifying after this many transport errors in one run, so a dead model does not burn the budget.
MAX_TRANSIENT_ERRORS = 3
_LOG = logging.getLogger("review_triage")


class ModelUnavailableError(RuntimeError):
    """Every classify attempt failed in transport and none succeeded.

    The run is recorded as an error, not as an ok run with zero classified reviews."""


@dataclass(frozen=True)
class Target:
    app_id: str
    country: str = "us"


@dataclass(frozen=True)
class Deps:
    store: ReviewStore
    fetch: Fetch
    complete: Complete
    # Injected so tests can record the pauses without waiting.
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep


def _utc_now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


async def run_pipeline(
    target: Target,
    deps: Deps,
    limits: Limits = LIMITS,
    now: Callable[[], str] = _utc_now,
) -> dict[str, Any]:
    store = deps.store
    run_id = await store.start_run(target.app_id, target.country, now())
    try:
        summary = await _run(target, deps, limits, now)
    except Exception as exc:
        await store.finish_run(run_id, "error", {"error": type(exc).__name__})
        raise
    await store.finish_run(run_id, "ok", summary)
    _LOG.info("run ok app=%s country=%s summary=%s", target.app_id, target.country, json.dumps(summary, sort_keys=True))
    return summary


async def _run(target: Target, deps: Deps, limits: Limits, now: Callable[[], str]) -> dict[str, Any]:
    store = deps.store

    async def page_already_stored(page: list[dict[str, Any]]) -> bool:
        # The feed is newest first: once a whole page is stored, older pages are stored too.
        return len(await _stored_ids(target, store, page)) == len(page)

    fetched = await fetch_all_reviews(
        target.app_id,
        target.country,
        deps.fetch,
        pacing=Pacing(max_pages=limits.max_pages, delay_s=limits.feed_delay_s),
        on_page=page_already_stored,
    )
    seen = await _stored_ids(target, store, fetched)
    fresh = [r for r in fetched if r["id"] not in seen]
    await store.insert_reviews(fresh)

    classification = await _classify_batch(target, deps, limits)
    has_news = bool(fresh) or classification["classified"] + classification["failed"] > 0
    digest = await _build_digest(target, deps, limits, now(), has_news)
    # The newest review date the feed served. A feed that stops moving shows here, even while every run is green.
    newest_feed = max((r["updatedAt"] for r in fetched if r.get("updatedAt")), default=None)
    return {
        "fetched": len(fetched),
        "newReviews": len(fresh),
        "newestFeedUpdated": newest_feed,
        **classification,
        "digest": digest,
    }


async def _stored_ids(target: Target, store: ReviewStore, reviews: list[dict[str, Any]]) -> set[str]:
    return await store.existing_ids(target.app_id, target.country, [r["id"] for r in reviews])


async def _classify_batch(target: Target, deps: Deps, limits: Limits) -> dict[str, int]:
    batch = await deps.store.unclassified(target.app_id, target.country, limits.classify_batch)
    updates: list[dict[str, Any]] = []
    transient = 0
    for index, review in enumerate(batch):
        if index:
            # A burst of calls hits the per-minute cap, and the cap answers 429 that short retries cannot outlast.
            await deps.sleep(limits.classify_interval_s)
        value = await _classify_one(review, deps, limits)
        if value is None:
            transient += 1
            if transient >= MAX_TRANSIENT_ERRORS:
                break
            continue
        updates.append({"id": review["id"], "value": value})

    await deps.store.set_classifications(target.app_id, target.country, updates)
    failed = sum(1 for u in updates if u["value"]["category"] == "unclassified")
    classified = len(updates) - failed
    if transient >= MAX_TRANSIENT_ERRORS and classified == 0:
        raise ModelUnavailableError(f"{transient} transport errors and no review classified")
    return {"classified": classified, "failed": failed, "transientErrors": transient}


async def _classify_one(review: dict[str, Any], deps: Deps, limits: Limits) -> dict[str, Any] | None:
    """Returns the value to store. None means a transient failure: the review stays pending for the next run.
    Bad model output is stored as 'unclassified', so it is not paid for again on every run."""
    try:
        raw = await deps.complete(build_classify_messages(review), limits.classify_max_tokens)
    except ModelConfigError:
        # A bad key or model id does not fix itself, so stop the run rather than count it as transient.
        raise
    except Exception as exc:
        # The message is the adapter's own (HTTP status or a timeout), never a secret. It shows the cause in the log.
        _LOG.warning("classify call failed, review left pending: %s", exc)
        return None
    parsed = parse_classification(raw)
    if parsed.ok:
        value: dict[str, Any] = parsed.value
        return value
    return {"category": "unclassified", "severity": None, "reason": parsed.error[:120]}


async def _build_digest(
    target: Target,
    deps: Deps,
    limits: Limits,
    created_at: str,
    has_news: bool,
) -> dict[str, Any]:
    # A digest that failed earlier must not wait for new reviews. A digest saved before the app name existed is
    # rebuilt once. The "app" key is stored even when the lookup failed (as null), so that case does not repeat.
    latest = await deps.store.latest_digest(target.app_id, target.country)
    if not has_news and latest is not None and "app" in latest["payload"]:
        return _skip("nothing new since the last digest")
    actionable = await _select_actionable(target, deps, limits)
    if len(actionable) < limits.digest_min_reviews:
        return _skip(f"not enough actionable reviews ({len(actionable)})")

    try:
        raw = await deps.complete(
            build_digest_messages(actionable, limits.digest_content_chars),
            limits.digest_max_tokens,
        )
    except Exception as exc:
        _LOG.warning("digest model call failed for app %s: %s", target.app_id, exc)
        return _skip(f"model error: {type(exc).__name__}")
    parsed = parse_digest(raw)
    if not parsed.ok:
        return _skip(f"digest output rejected: {parsed.error}")

    verified = verify_digest(parsed.value, {str(r["id"]): r for r in actionable})
    if not verified["themes"]:
        return {"skipped": "no theme passed verification", "dropped": len(verified["dropped"])}
    app_info = await fetch_app_info(target.app_id, target.country, deps.fetch)
    details = {"reviewCount": len(actionable), "app": app_info}
    return await _persist_digest(target, deps, verified, created_at, details)


async def _select_actionable(target: Target, deps: Deps, limits: Limits) -> list[dict[str, Any]]:
    recent = await deps.store.recent_classified(target.app_id, target.country, limits.digest_window)
    return [r for r in recent if r["category"] in limits.categories][: limits.digest_max_reviews]


async def _persist_digest(
    target: Target,
    deps: Deps,
    verified: dict[str, Any],
    created_at: str,
    details: dict[str, Any],
) -> dict[str, Any]:
    # details carries reviewCount and app (the name from the lookup, or None).
    payload = {
        "appId": target.app_id,
        "country": target.country,
        "createdAt": created_at,
        "payload": {
            "themes": verified["themes"],
            "dropped": verified["dropped"],
            **details,
        },
        "kept": len(verified["themes"]),
        "dropped": len(verified["dropped"]),
    }
    await deps.store.save_digest(payload)
    return {
        "createdAt": created_at,
        "kept": payload["kept"],
        "dropped": payload["dropped"],
        "reviewCount": details["reviewCount"],
    }


def _skip(reason: str) -> dict[str, Any]:
    return {"skipped": reason}
