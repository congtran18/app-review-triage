"""Tunable limits in one place. Values keep one run inside Cloudflare Free-plan budgets:
about 10 RSS pages, a few storage calls, and up to `classify_batch` model calls."""

from dataclasses import dataclass, field

# Only these categories feed the digest. Praise is stored but not summarized.
DIGEST_CATEGORIES: tuple[str, ...] = ("bug", "complaint", "feature_request")


@dataclass(frozen=True)
class Limits:
    max_pages: int = 10  # Apple RSS exposes at most 10 pages (about 500 reviews)
    feed_delay_s: float = 0.3  # pause between RSS pages
    classify_batch: int = 20  # reviews classified per run
    classify_interval_s: float = 4.0  # pause between classify calls, so a run does not burst past the per-minute cap
    classify_max_tokens: int = 120
    digest_window: int = 200  # classified reviews considered for the digest
    digest_max_reviews: int = 60  # reviews sent to the digest prompt (cost control)
    digest_content_chars: int = 300  # characters of each review sent to the digest prompt
    digest_max_tokens: int = 800  # room for 5 themes with quotes
    digest_min_reviews: int = 3
    categories: tuple[str, ...] = field(default=DIGEST_CATEGORIES)


LIMITS = Limits()

USER_AGENT = "app-review-triage/0.2"
