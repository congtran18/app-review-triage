"""One set of behavior checks, run against MemoryStore and against D1Store on SQLite with the real migration,
both through the Worker binding shape and through the REST binding that the ingest job uses.
If the two stores disagree, a test here fails. That is the point of the contract."""

import sqlite3

import pytest
from helpers import review, run
from sqlite_d1 import new_sqlite_db, rest_fake

from review_triage.infra.d1_rest import RestDatabase
from review_triage.infra.store import D1Store, MemoryStore

APP = "389801252"


@pytest.fixture(params=["memory", "sqlite", "rest"])
def store(request: pytest.FixtureRequest) -> MemoryStore | D1Store:
    if request.param == "memory":
        return MemoryStore()
    db = new_sqlite_db()
    if request.param == "sqlite":
        return D1Store(db)
    # The same SQL, sent through the REST binding to the same SQLite database.
    return D1Store(RestDatabase("acct", "db-id", "token", rest_fake(db, "token")))


def ids(rows: list[dict]) -> list[str]:
    return [r["id"] for r in rows]


def digest(created: str, country: str = "us") -> dict:
    return {
        "appId": APP,
        "country": country,
        "createdAt": created,
        "payload": {"themes": [{"title": "T"}], "dropped": [], "reviewCount": 3},
        "kept": 1,
        "dropped": 0,
    }


def test_existing_ids_reports_only_what_was_inserted(store):
    run(store.insert_reviews([review("1", "a"), review("2", "b")]))
    assert run(store.existing_ids(APP, "us", ["1", "3"])) == {"1"}


def test_existing_ids_handles_more_than_one_query_chunk(store):
    run(store.insert_reviews([review(str(i), "x") for i in range(120)]))
    expected = {str(i) for i in range(120)}
    assert run(store.existing_ids(APP, "us", sorted(expected))) == expected


def test_duplicate_insert_keeps_one_row(store):
    run(store.insert_reviews([review("1", "first")]))
    run(store.insert_reviews([review("1", "second")]))
    assert ids(run(store.unclassified(APP, "us", 10))) == ["1"]


def test_same_review_id_in_two_countries_is_stored_separately(store):
    run(store.insert_reviews([review("1", "us copy"), {**review("1", "gb copy"), "country": "gb"}]))
    assert run(store.existing_ids(APP, "gb", ["1"])) == {"1"}
    assert ids(run(store.unclassified(APP, "us", 10))) == ["1"]
    assert ids(run(store.unclassified(APP, "gb", 10))) == ["1"]


def test_unclassified_is_newest_first_and_limited(store):
    run(
        store.insert_reviews(
            [
                review("old", "x", updated="2026-01-01T00:00:00Z"),
                review("new", "x", updated="2026-06-01T00:00:00Z"),
                review("mid", "x", updated="2026-03-01T00:00:00Z"),
            ]
        )
    )
    assert ids(run(store.unclassified(APP, "us", 2))) == ["new", "mid"]


def test_classification_takes_a_review_out_of_the_queue(store):
    run(store.insert_reviews([review("1", "x")]))
    run(store.set_classifications(APP, "us", [{"id": "1", "value": {"category": "bug", "severity": 3, "reason": "r"}}]))
    assert run(store.unclassified(APP, "us", 10)) == []
    assert ids(run(store.recent_classified(APP, "us", 10))) == ["1"]


def test_unclassified_marker_is_neither_queued_nor_recent(store):
    run(store.insert_reviews([review("1", "x")]))
    marker = {"category": "unclassified", "severity": None, "reason": "bad output"}
    run(store.set_classifications(APP, "us", [{"id": "1", "value": marker}]))
    assert run(store.unclassified(APP, "us", 10)) == []
    assert run(store.recent_classified(APP, "us", 10)) == []


def test_latest_digest_is_scoped_by_app_and_country(store):
    run(store.save_digest(digest("T1")))
    run(store.save_digest(digest("T2")))
    run(store.save_digest(digest("T9", country="gb")))
    latest = run(store.latest_digest(APP, "us"))
    assert latest["createdAt"] == "T2"
    assert latest["payload"]["themes"] == [{"title": "T"}]
    assert (latest["kept"], latest["dropped"]) == (1, 0)
    assert run(store.latest_digest("111111111", "us")) is None


def test_sqlite_run_log_records_start_then_finish():
    db = new_sqlite_db()
    store = D1Store(db)
    run_id = run(store.start_run(APP, "us", "T1"))
    run(store.finish_run(run_id, "ok", {"fetched": 2}))
    rows = db.conn.execute("SELECT status, summary FROM runs ORDER BY id").fetchall()
    assert rows == [("ok", '{"fetched": 2}')]


def test_a_run_that_never_finishes_stays_running():
    # Simulates a run the platform killed: start is written, finish never runs.
    db = new_sqlite_db()
    store = D1Store(db)
    run(store.start_run(APP, "us", "T1"))
    assert db.conn.execute("SELECT status, summary FROM runs").fetchall() == [("running", "{}")]


def test_sqlite_rejects_a_run_status_outside_the_contract():
    db = new_sqlite_db()
    run_id = run(D1Store(db).start_run(APP, "us", "T1"))
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        run(D1Store(db).finish_run(run_id, "maybe", {}))
