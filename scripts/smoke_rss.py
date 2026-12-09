"""Live check against the real Apple RSS feed. No API key or Cloudflare account needed.

Usage: .venv/bin/python scripts/smoke_rss.py [app_id] [country]
Also runs the full pipeline on the live reviews with a stub model, to exercise verification on real text."""

import asyncio
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from review_triage.app.pipeline import Deps, Target, run_pipeline
from review_triage.infra.http import httpx_fetch
from review_triage.infra.store import MemoryStore
from review_triage.ingest.rss import Pacing, fetch_all_reviews


async def stub_model(messages, max_tokens):
    """Deterministic stand-in for the LLM. Verification runs on real review text."""
    if messages[0]["content"].startswith("You classify"):
        rating = int(messages[1]["content"].split("Rating: ")[1][0])
        cat = "complaint" if rating <= 2 else "praise"
        return json.dumps({"category": cat, "severity": 2, "reason": "stub"})
    # Quote the first 40 characters of up to two real reviews, plus one paraphrase that must be dropped.
    rows = [line for line in messages[1]["content"].splitlines() if line.startswith("[")]
    themes: list[dict] = []
    for title, row in zip(("A", "B"), rows[:2], strict=False):
        rid, rest = row[1:].split("] ", 1)
        text = rest.split(") ", 1)[1]
        themes.append(
            {
                "title": title,
                "category": "complaint",
                "review_ids": [rid],
                "quote": {"review_id": rid, "text": text[:40]},
            }
        )
    if rows:
        rid = rows[0][1:].split("] ", 1)[0]
        themes.append(
            {
                "title": "Paraphrase",
                "category": "complaint",
                "review_ids": [rid],
                "quote": {"review_id": rid, "text": "the app is very bad"},
            }
        )
    return json.dumps({"themes": themes})


async def main(app_id: str, country: str) -> None:
    reviews = await fetch_all_reviews(app_id, country, httpx_fetch, pacing=Pacing(delay_s=0.2))
    times = sorted(r["updatedAt"] for r in reviews if r["updatedAt"])
    print(
        json.dumps(
            {
                "appId": app_id,
                "country": country,
                "reviewsFetched": len(reviews),
                "ratingCounts": dict(sorted(Counter(r["rating"] for r in reviews).items())),
                "distinctVersions": len({r["version"] for r in reviews if r["version"]}),
                "missingVersionCount": sum(1 for r in reviews if not r["version"]),
                "oldestUpdatedAtUtc": times[0] if times else None,
                "newestUpdatedAtUtc": times[-1] if times else None,
            },
            indent=2,
        )
    )

    store = MemoryStore()
    result = await run_pipeline(Target(app_id, country), Deps(store, httpx_fetch, stub_model))
    print("pipeline:", json.dumps(result, indent=2))
    digest = await store.latest_digest(app_id, country)
    if digest:
        print("kept quotes:", [t["quote"]["text"] for t in digest["payload"]["themes"]])
        print("dropped:", [d["title"] for d in digest["payload"]["dropped"]])


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "389801252", sys.argv[2] if len(sys.argv) > 2 else "us"))
