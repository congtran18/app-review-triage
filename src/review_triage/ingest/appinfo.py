"""App name and store facts from Apple's lookup API, shown in the digest header.

The lookup is optional. A failure returns None and the digest is still built, so a missing name never stops a run.
It goes through the same injected fetch as the RSS feed, so the GitHub runner reaches it the same way."""

import json
import logging
from typing import Any
from urllib.parse import urlencode

from review_triage.ingest.rss import Fetch

LOOKUP_URL = "https://itunes.apple.com/lookup"
_LOG = logging.getLogger("review_triage")


def build_lookup_url(app_id: str, country: str) -> str:
    return LOOKUP_URL + "?" + urlencode({"id": app_id, "country": country})


async def fetch_app_info(app_id: str, country: str, fetch: Fetch) -> dict[str, Any] | None:
    """Returns {name, seller, rating, ratingCount} or None. Never raises: the name is optional."""
    try:
        status, body = await fetch(build_lookup_url(app_id, country))
        if status != 200:
            _LOG.warning("app lookup returned HTTP %s for app %s", status, app_id)
            return None
        results = json.loads(body).get("results") or []
    except Exception as exc:
        # Only the exception type is logged, the same rule as the rest of the pipeline.
        _LOG.warning("app lookup failed for app %s: %s", app_id, type(exc).__name__)
        return None
    if not results or not isinstance(results[0], dict):
        return None
    first = results[0]
    name = str(first.get("trackName") or "").strip()
    if not name:
        return None
    return {
        "name": name[:120],
        "seller": str(first.get("sellerName") or "")[:120] or None,
        "rating": first.get("averageUserRating"),
        "ratingCount": first.get("userRatingCount"),
    }
