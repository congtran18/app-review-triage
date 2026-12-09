"""Apple customer-reviews RSS feed. Public, no API key, not a documented API, so it may change without notice.
Shape checked against a live response on 2026-12-08: page 1 holds 50 entries, all reviews.
Page 11 returns HTTP 400, so the feed exposes at most 10 pages (about 500 reviews)."""

import asyncio
import contextlib
import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

MAX_PAGES = 10
RETRY_BACKOFF_S = 0.5  # multiplied by the attempt number; tests set it to 0
_RETRIED_ATTEMPTS = 2  # the final attempt after these is not wrapped, so its error reaches the caller
_COUNTRY_RE = re.compile(r"[a-z]{2}")
_APP_ID_RE = re.compile(r"[0-9]{5,12}")

# fetch(url) -> (status_code, body_text). Injected so tests and the Worker can supply different transports.
Fetch = Callable[[str], Awaitable[tuple[int, str]]]
OnPage = Callable[[list[dict[str, Any]]], Awaitable[bool]]


@dataclass(frozen=True)
class Pacing:
    """Page limit and pause between pages, grouped to keep fetch_all_reviews' signature short."""

    max_pages: int = MAX_PAGES
    delay_s: float = 0.3


DEFAULT_PACING = Pacing()


class FeedError(RuntimeError):
    pass


def build_feed_url(app_id: str, country: str = "us", page: int = 1) -> str:
    if not _APP_ID_RE.fullmatch(app_id):
        raise ValueError(f"invalid app_id: {app_id}")
    if not _COUNTRY_RE.fullmatch(country):
        raise ValueError(f"invalid country: {country}")
    if not 1 <= page <= MAX_PAGES:
        raise ValueError(f"page out of range 1..{MAX_PAGES}: {page}")
    return f"https://itunes.apple.com/{country}/rss/customerreviews/page={page}/id={app_id}/sortby=mostrecent/json"


def to_utc_iso(label: str | None) -> str | None:
    """Converts an Apple timestamp such as 2026-12-06T22:04:00-07:00 to UTC ISO, so string order matches time order."""
    if not label:
        return None
    try:
        parsed = datetime.fromisoformat(label)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None  # refuse to guess a timezone
    return parsed.astimezone(UTC).isoformat().replace("+00:00", "Z")


def parse_reviews(feed: dict[str, Any], app_id: str, country: str = "us") -> list[dict[str, Any]]:
    """Turns one feed page into normalized reviews. Rows without a valid id or rating are dropped, not guessed."""
    feed_node = feed.get("feed")
    entries = feed_node.get("entry") if isinstance(feed_node, dict) else None
    if not isinstance(entries, list):
        return []
    out: list[dict[str, Any]] = []
    for entry in entries:
        if not isinstance(entry, dict) or "im:rating" not in entry:
            continue  # not a review row
        rating = _int_label(entry["im:rating"], default=0)
        review_id = _label(entry.get("id"))
        if not review_id or not 1 <= rating <= 5:
            continue
        out.append(_to_review(entry, review_id, rating, app_id, country))
    return out


def _label(node: Any) -> str | None:
    return node.get("label") if isinstance(node, dict) else None


def _int_label(node: Any, default: int) -> int:
    """Reads an integer label. A missing or non-numeric value falls back to the default."""
    text = _label(node)
    if text is None:
        return default
    try:
        return int(text)
    except ValueError:
        return default


def _to_review(entry: dict[str, Any], review_id: str, rating: int, app_id: str, country: str) -> dict[str, Any]:
    author = entry.get("author")
    return {
        "id": review_id,
        "appId": app_id,
        "country": country,
        "rating": rating,
        "version": _label(entry.get("im:version")),
        "title": _label(entry.get("title")) or "",
        "content": _label(entry.get("content")) or "",
        "author": _label(author.get("name")) if isinstance(author, dict) else None,
        "updatedAt": to_utc_iso(_label(entry.get("updated"))),
        "votes": _int_label(entry.get("im:voteCount"), default=0),
    }


async def _get_with_retry(url: str, fetch: Fetch) -> tuple[int, str]:
    """Retries transport errors and 5xx responses with a short backoff. The last attempt's result is final."""
    for attempt in range(_RETRIED_ATTEMPTS):
        with contextlib.suppress(Exception):  # transport error: fall through to the backoff and try again
            status, body = await fetch(url)
            if status < 500:
                return status, body
        await asyncio.sleep(RETRY_BACKOFF_S * (attempt + 1))
    return await fetch(url)


def _load_page(body: str, page: int) -> dict[str, Any]:
    try:
        payload = json.loads(body)
    except json.JSONDecodeError as exc:
        raise FeedError(f"RSS page {page} is not valid JSON") from exc
    return payload if isinstance(payload, dict) else {}


async def _fetch_page(app_id: str, country: str, page: int, fetch: Fetch) -> list[dict[str, Any]] | None:
    """Returns the reviews on one page. None means the feed has ended. Raises FeedError on a real failure."""
    status, body = await _get_with_retry(build_feed_url(app_id, country, page), fetch)
    if status in (400, 404):
        if page == 1:
            raise FeedError(f"RSS page 1 returned HTTP {status} for app {app_id} ({country})")
        return None  # past the end of the feed
    if status >= 400:
        raise FeedError(f"RSS page {page} returned HTTP {status}")
    return parse_reviews(_load_page(body, page), app_id, country)


async def fetch_all_reviews(
    app_id: str,
    country: str,
    fetch: Fetch,
    *,
    pacing: Pacing = DEFAULT_PACING,
    on_page: OnPage | None = None,
) -> list[dict[str, Any]]:
    """Pages through the feed, newest first.

    Stops at an empty page after page 1, at HTTP 400/404 after page 1, at pacing.max_pages, or when on_page(reviews)
    returns True. on_page lets the caller stop once a whole page is already stored, which saves calls on every run.
    A failure on page 1 is an error, not "no reviews". So is an empty page 1 with HTTP 200. Apple sometimes
    answers that way, and a watched app always has reviews, so the run must fail and show it."""
    by_id: dict[str, dict[str, Any]] = {}
    page_limit = min(pacing.max_pages, MAX_PAGES)
    for page in range(1, page_limit + 1):
        reviews = await _fetch_page(app_id, country, page, fetch)
        if not reviews:
            if page == 1 and reviews is not None:
                raise FeedError(f"RSS page 1 has no reviews for app {app_id} ({country})")
            break  # None: the feed ended after an earlier page
        by_id.update({r["id"]: r for r in reviews})
        if on_page and await on_page(reviews):
            break
        if pacing.delay_s > 0 and page < page_limit:
            await asyncio.sleep(pacing.delay_s)
    return list(by_id.values())
