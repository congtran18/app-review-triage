import logging
from dataclasses import replace
from datetime import datetime, timedelta

import pytest
from helpers import StubModel, paged_fetch, review, run

from review_triage.app.pipeline import Deps, ModelUnavailableError, Target, run_pipeline
from review_triage.config import LIMITS
from review_triage.infra.llm import ModelConfigError
from review_triage.infra.store import MemoryStore
from review_triage.ingest.rss import FeedError

APP = "389801252"
FEED = [
    review("1", "Crashes every time I open the camera."),
    review("2", "Please add dark mode.", rating=3),
    review("3", "Login loop after update, cannot get in."),
    review("4", "Love it, great design.", rating=5),
]
PAGES = [FEED[:2], FEED[2:]]  # page size 2, newest first
LIMITS_TEST = replace(
    LIMITS, digest_min_reviews=3, feed_delay_s=0.0, classify_interval_s=0.0
)  # no pauses in unit tests


def pipeline(store, pages=PAGES, model=None, visits=None):
    model = model or StubModel()
    deps = Deps(store=store, fetch=paged_fetch(pages, visits), complete=model)
    return run(run_pipeline(Target(APP, "us"), deps, LIMITS_TEST, now=lambda: "T1")), model


def test_first_run_stores_classifies_and_saves_a_verified_digest():
    store = MemoryStore()
    res, model = pipeline(store)
    assert res["fetched"] == 4
    assert res["newReviews"] == 4
    # The feed label is 00:00 at UTC-7, so the stored value is the same instant in UTC.
    assert res["newestFeedUpdated"] == "2026-12-03T07:00:00Z"
    assert res["classified"] == 4
    assert res["failed"] == 0
    assert model.classify_calls == 4
    assert model.digest_calls == 1
    assert res["digest"] == {"createdAt": "T1", "kept": 2, "dropped": 1, "reviewCount": 3}

    saved = run(store.latest_digest(APP, "us"))
    assert [t["title"] for t in saved["payload"]["themes"]] == ["Camera crash", "Login loop"]
    assert saved["payload"]["dropped"][0]["title"] == "Invented"


def test_budgets_come_from_limits():
    store = MemoryStore()
    _, model = pipeline(store)
    assert LIMITS_TEST.classify_max_tokens in model.max_tokens_seen
    assert LIMITS_TEST.digest_max_tokens in model.max_tokens_seen


def test_second_run_fetches_only_page_one_and_skips_the_digest_when_nothing_is_new():
    store = MemoryStore()
    pipeline(store)
    visits: list[int] = []
    res, model = pipeline(store, visits=visits)
    assert visits == [1], "page 1 is already stored, so page 2 must not be requested"
    assert res["newReviews"] == 0
    assert res["classified"] == 0
    assert model.classify_calls == 0
    assert res["digest"] == {"skipped": "nothing new since the last digest"}
    assert model.digest_calls == 0, "no digest model call when nothing changed"


def test_rejected_output_is_marked_unclassified_and_not_retried():
    store = MemoryStore()
    pipeline(store, model=StubModel(fail_classify_for=("Crashes",)))
    _, model = pipeline(store, model=StubModel(fail_classify_for=("Crashes",)))
    assert model.classify_calls == 0, "a rejected review must not be paid for again"
    row = next(r for (a, c, i), r in store.reviews.items() if i == "1")
    assert row["category"] == "unclassified"


def test_transport_errors_leave_reviews_pending_for_the_next_run():
    store = MemoryStore()
    res, _ = pipeline(store, model=StubModel(transport_failures=2))
    assert res["transientErrors"] == 2
    pending = [r for r in store.reviews.values() if r["category"] is None]
    assert len(pending) == 2

    res2, _ = pipeline(store)
    assert res2["classified"] == 2


def test_run_stops_after_repeated_transport_errors_and_is_recorded_as_an_error():
    store = MemoryStore()
    model = StubModel(transport_failures=1000)
    with pytest.raises(ModelUnavailableError):
        pipeline(store, model=model)
    assert model.classify_calls == 3
    assert store.runs[-1]["status"] == "error"
    assert store.runs[-1]["summary"] == {"error": "ModelUnavailableError"}
    assert len(store.reviews) == 4  # the feed was stored before the model failed, so the next run has work


def test_digest_skipped_when_too_few_actionable_reviews():
    store = MemoryStore()
    single = [[review("9", "Crashes every time I open the camera.")]]
    res, model = pipeline(store, pages=single)
    assert res["digest"]["skipped"].startswith("not enough actionable reviews")
    assert model.digest_calls == 0


def test_digest_model_error_is_reported_not_raised():
    store = MemoryStore()

    class DigestDown(StubModel):
        async def __call__(self, messages, max_tokens):
            if messages[0]["content"].startswith("You classify"):
                return await super().__call__(messages, max_tokens)
            raise TimeoutError("upstream timeout")

    res, _ = pipeline(store, model=DigestDown())
    assert res["digest"]["skipped"] == "model error: TimeoutError"
    assert run(store.latest_digest(APP, "us")) is None


def test_digest_that_fails_to_parse_is_not_saved():
    store = MemoryStore()

    class Broken(StubModel):
        async def __call__(self, messages, max_tokens):
            if messages[0]["content"].startswith("You classify"):
                return '{"category":"complaint","severity":2,"reason":"x"}'
            return "no json today"

    res, _ = pipeline(store, model=Broken())
    assert "digest output rejected" in res["digest"]["skipped"]
    assert run(store.latest_digest(APP, "us")) is None


def test_digest_where_no_theme_passes_verification_is_not_saved():
    store = MemoryStore()
    paraphrase = '{"themes":[{"title":"P","review_ids":["1"],"quote":{"review_id":"1","text":"It is bad"}}]}'
    res, _ = pipeline(store, model=StubModel(digest=paraphrase))
    assert res["digest"]["skipped"] == "no theme passed verification"
    assert run(store.latest_digest(APP, "us")) is None


def test_every_successful_run_is_recorded_in_the_run_log():
    store = MemoryStore()
    pipeline(store)
    assert [r["status"] for r in store.runs] == ["ok"]
    assert store.runs[0]["summary"]["newReviews"] == 4
    assert store.runs[0]["startedAt"] == "T1"


def test_feed_failure_propagates_writes_no_reviews_and_is_recorded_as_an_error():
    store = MemoryStore()

    async def down(_url):
        return 503, ""

    with pytest.raises(FeedError, match="HTTP 503"):
        run(run_pipeline(Target(APP, "us"), Deps(store=store, fetch=down, complete=StubModel()), LIMITS_TEST))
    assert store.reviews == {}
    assert store.runs[-1]["status"] == "error"
    assert store.runs[-1]["summary"] == {"error": "FeedError"}


def test_default_clock_writes_a_utc_timestamp():
    deps = Deps(store=MemoryStore(), fetch=paged_fetch(PAGES), complete=StubModel())
    res = run(run_pipeline(Target(APP, "us"), deps, LIMITS_TEST))
    created = res["digest"]["createdAt"]
    assert datetime.fromisoformat(created.replace("Z", "+00:00")).utcoffset() == timedelta(0)


def test_a_run_is_visible_as_running_while_it_executes():
    store = MemoryStore()
    seen: list[str] = []

    class Spy(StubModel):
        async def __call__(self, messages, max_tokens):
            seen.extend(r["status"] for r in store.runs)
            return await super().__call__(messages, max_tokens)

    pipeline(store, model=Spy())
    assert seen and set(seen) == {"running"}
    assert store.runs[-1]["status"] == "ok"


def test_a_configuration_error_stops_the_run_instead_of_counting_transient_errors():
    store = MemoryStore()

    async def refused(messages, max_tokens):
        raise ModelConfigError("gemini returned HTTP 401")

    with pytest.raises(ModelConfigError):
        pipeline(store, model=refused)
    assert store.runs[-1]["status"] == "error"
    assert store.runs[-1]["summary"] == {"error": "ModelConfigError"}


def test_a_failed_digest_is_built_on_the_next_run_even_when_nothing_is_new():
    store = MemoryStore()
    _, first = pipeline(store, model=StubModel(digest="not json at all"))
    assert first.digest_calls == 1
    assert run(store.latest_digest(APP, "us")) is None, "the rejected digest must not be saved"

    res, second = pipeline(store)
    assert second.digest_calls == 1, "no new reviews, but no digest exists, so the digest is rebuilt"
    assert res["classified"] == 0 and res["newReviews"] == 0
    assert run(store.latest_digest(APP, "us")) is not None


def test_model_failure_on_digest_logs_the_reason_and_skips(caplog):
    class DownOnDigest(StubModel):
        async def __call__(self, messages, max_tokens):
            if messages[0]["content"].startswith("You classify"):
                return await super().__call__(messages, max_tokens)
            raise RuntimeError("gemini returned HTTP 503 after retries")

    caplog.set_level(logging.WARNING, logger="review_triage")
    store = MemoryStore()
    res, _ = pipeline(store, model=DownOnDigest())
    assert res["digest"] == {"skipped": "model error: RuntimeError"}
    assert "gemini returned HTTP 503 after retries" in caplog.text


def test_a_transient_classify_error_is_logged_with_its_cause(caplog):
    caplog.set_level(logging.WARNING, logger="review_triage")
    pipeline(MemoryStore(), model=StubModel(transport_failures=1))
    assert "classify call failed, review left pending: upstream timeout" in caplog.text


def test_classify_calls_are_paused_between_reviews_not_before_the_first():
    pauses: list[float] = []

    async def record(seconds):
        pauses.append(seconds)

    deps = Deps(store=MemoryStore(), fetch=paged_fetch(PAGES), complete=StubModel(), sleep=record)
    run(run_pipeline(Target(APP, "us"), deps, replace(LIMITS_TEST, classify_interval_s=2.5), now=lambda: "T1"))
    # Four reviews are classified, so three pauses sit between them.
    assert pauses.count(2.5) == 3


def test_the_digest_stores_the_app_name_from_the_lookup():
    store = MemoryStore()
    pipeline(store)
    assert store.digests[-1]["payload"]["app"] == {
        "name": "Test App",
        "seller": "Test Seller",
        "rating": None,
        "ratingCount": None,
    }


def test_a_failed_lookup_stores_a_null_app_and_the_run_still_succeeds():
    store = MemoryStore()
    feed = paged_fetch(PAGES)

    async def no_lookup(url):
        if "itunes.apple.com/lookup" in url:
            return 503, ""
        return await feed(url)

    deps = Deps(store=store, fetch=no_lookup, complete=StubModel())
    res = run(run_pipeline(Target(APP, "us"), deps, LIMITS_TEST, now=lambda: "T1"))
    assert store.digests[-1]["payload"]["app"] is None
    assert res["digest"]["kept"] >= 1


def test_a_digest_saved_before_app_names_is_rebuilt_once_when_nothing_is_new():
    store = MemoryStore()
    pipeline(store)
    del store.digests[-1]["payload"]["app"]  # what a digest saved before this change looks like
    res, _model = pipeline(store)  # same feed, so nothing new
    assert res["newReviews"] == 0
    assert "skipped" not in res["digest"]
    assert store.digests[-1]["payload"]["app"]["name"] == "Test App"

    # The rebuilt digest now carries "app", so the next run with nothing new skips the model again.
    res_again, _ = pipeline(store)
    assert res_again["digest"] == {"skipped": "nothing new since the last digest"}
