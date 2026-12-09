"""Shared test doubles: a fake model, a fake paged feed, and fixture loading."""

import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

FIXTURE = Path(__file__).parent / "fixtures" / "rss_sample.json"

# Keyword -> reply. The first keyword found in the review text decides the classification.
_CLASSIFY_RULES: tuple[tuple[str, str], ...] = (
    ("Crashes", '{"category":"bug","severity":3,"reason":"crashes on camera open"}'),
    ("dark mode", '{"category":"feature_request","severity":1,"reason":"asks for dark mode"}'),
    ("Login", '{"category":"bug","severity":3,"reason":"login loop"}'),
)
_DEFAULT_CLASSIFY = '{"category":"praise","severity":1,"reason":"positive"}'
# Two real quotes and one invented quote. Verification must keep the first two and drop the third.
DEFAULT_DIGEST: dict[str, Any] = {
    "themes": [
        {
            "title": "Camera crash",
            "category": "bug",
            "review_ids": ["1"],
            "quote": {"review_id": "1", "text": "Crashes every time I open the camera."},
        },
        {
            "title": "Login loop",
            "category": "bug",
            "review_ids": ["3"],
            "quote": {"review_id": "3", "text": "Login loop after update, cannot get in."},
        },
        {
            "title": "Invented",
            "category": "bug",
            "review_ids": ["3"],
            "quote": {"review_id": "3", "text": "The app is slow."},
        },
    ]
}


def load_feed_fixture() -> dict[str, Any]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def review(rid: str, content: str, rating: int = 1, updated: str = "2026-12-03T00:00:00Z") -> dict[str, Any]:
    return {
        "id": rid,
        "appId": "389801252",
        "country": "us",
        "rating": rating,
        "version": "1.0",
        "title": f"t{rid}",
        "content": content,
        "author": "a",
        "updatedAt": updated,
        "votes": 0,
    }


def feed_page_json(reviews: list[dict[str, Any]]) -> str:
    """Builds one RSS page in the same shape Apple returns, from normalized review dicts."""
    entries = [
        {
            "id": {"label": r["id"]},
            "im:rating": {"label": str(r["rating"])},
            "im:version": {"label": r["version"]},
            "title": {"label": r["title"]},
            "content": {"label": r["content"]},
            "author": {"name": {"label": r["author"]}},
            "updated": {"label": "2026-12-03T00:00:00-07:00"},
            "im:voteCount": {"label": "0"},
        }
        for r in reviews
    ]
    return json.dumps({"feed": {"entry": entries}})


def paged_fetch(pages: list[list[dict[str, Any]]], visits: list[int] | None = None) -> Callable:
    """Fake transport. Page N (1-based) returns the Nth list; later pages return HTTP 400 like the real feed."""

    async def fetch(url: str) -> tuple[int, str]:
        if "itunes.apple.com/lookup" in url:
            return 200, '{"resultCount":1,"results":[{"trackName":"Test App","sellerName":"Test Seller"}]}'
        page = int(url.split("page=")[1].split("/", maxsplit=1)[0])
        if visits is not None:
            visits.append(page)
        if page > len(pages):
            return 400, ""
        return 200, feed_page_json(pages[page - 1])

    return fetch


def run(coro):
    return asyncio.run(coro)


class StubModel:
    """Answers classify and digest prompts. Behavior is decided by simple keywords, so tests are deterministic."""

    def __init__(self, fail_classify_for: tuple[str, ...] = (), transport_failures: int = 0, digest: Any = None):
        self.classify_calls = 0
        self.digest_calls = 0
        self.max_tokens_seen: list[int] = []
        self._transport_left = transport_failures
        self._fail_for = fail_classify_for
        self._digest = digest

    async def __call__(self, messages: list[dict[str, str]], max_tokens: int) -> str:
        self.max_tokens_seen.append(max_tokens)
        if messages[0]["content"].startswith("You classify"):
            self.classify_calls += 1
            if self._transport_left > 0:
                self._transport_left -= 1
                raise TimeoutError("upstream timeout")
            return self._classify_reply(messages[1]["content"])
        self.digest_calls += 1
        if self._digest is not None:
            return self._digest
        return json.dumps(DEFAULT_DIGEST)

    def _classify_reply(self, text: str) -> str:
        if any(s in text for s in self._fail_for):
            return "not json at all"
        for keyword, reply in _CLASSIFY_RULES:
            if keyword in text:
                return reply
        return _DEFAULT_CLASSIFY
