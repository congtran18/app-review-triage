from helpers import review, run

from review_triage.infra.store import MemoryStore

APP = "389801252"


def test_insert_keeps_the_first_copy_of_a_review():
    store = MemoryStore()
    run(store.insert_reviews([review("1", "first")]))
    run(store.insert_reviews([review("1", "second")]))
    assert store.reviews[(APP, "us", "1")]["content"] == "first"


def test_existing_ids_reports_only_stored_ids():
    store = MemoryStore()
    run(store.insert_reviews([review("1", "x")]))
    assert run(store.existing_ids(APP, "us", ["1", "2"])) == {"1"}


def test_set_classifications_ignores_unknown_ids():
    store = MemoryStore()
    run(store.insert_reviews([review("1", "x")]))
    run(store.set_classifications(APP, "us", [{"id": "999", "value": {"category": "bug"}}]))
    assert store.reviews[(APP, "us", "1")]["category"] is None


def test_unclassified_returns_newest_first_and_respects_the_limit():
    store = MemoryStore()
    run(
        store.insert_reviews(
            [
                review("old", "x", updated="2026-01-01T00:00:00Z"),
                review("new", "x", updated="2026-06-01T00:00:00Z"),
                review("mid", "x", updated="2026-03-01T00:00:00Z"),
            ]
        )
    )
    assert [r["id"] for r in run(store.unclassified(APP, "us", 2))] == ["new", "mid"]


def test_recent_classified_skips_the_unclassified_marker():
    store = MemoryStore()
    run(store.insert_reviews([review("1", "x"), review("2", "x")]))
    run(
        store.set_classifications(
            APP,
            "us",
            [
                {"id": "1", "value": {"category": "bug", "severity": 2, "reason": "r"}},
                {"id": "2", "value": {"category": "unclassified", "severity": None, "reason": "r"}},
            ],
        )
    )
    assert [r["id"] for r in run(store.recent_classified(APP, "us", 10))] == ["1"]


def test_latest_digest_is_scoped_to_app_and_country():
    store = MemoryStore()
    run(store.save_digest({"appId": APP, "country": "us", "createdAt": "T1", "payload": {}, "kept": 0, "dropped": 0}))
    assert run(store.latest_digest(APP, "gb")) is None
    assert run(store.latest_digest(APP, "us"))["createdAt"] == "T1"
