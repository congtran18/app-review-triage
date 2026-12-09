"""The freshness check, with the D1 REST API answered by SQLite. No network, no clock: `now` is passed in."""

import logging
from datetime import UTC, datetime, timedelta

import pytest
from sqlite_d1 import new_sqlite_db, rest_fake

from review_triage.app.apps import AppRef
from review_triage.watchdog import (
    EXIT_CONFIG,
    EXIT_OK,
    EXIT_STALE,
    failed_digests,
    main,
    stale_apps,
    stale_reviews,
)

TOKEN = "cf-token-marker"  # noqa: S105 - a placeholder, not a credential
NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)


def stamp(hours_ago: float) -> str:
    return (NOW - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def env(**overrides):
    base = {
        "APPS": "389801252:us",
        "CF_ACCOUNT_ID": "acct",
        "CF_D1_DATABASE_ID": "db-id",
        "CF_API_TOKEN": TOKEN,
    }
    base.update(overrides)
    return base


def db_with_runs(rows, reviews=None):
    """`rows`: (app_id, country, started_at, status). `reviews`: (app_id, country, updated_at).
    By default, one review arrives an hour before NOW for the app under test, so only the job check varies."""
    db = new_sqlite_db()
    for app_id, country, started_at, status in rows:
        db.conn.execute(
            "INSERT INTO runs (app_id, country, started_at, status, summary) VALUES (?, ?, ?, ?, '{}')",
            (app_id, country, started_at, status),
        )
    if reviews is None:
        reviews = [("389801252", "us", stamp(1))]
    for i, (app_id, country, updated_at) in enumerate(reviews):
        db.conn.execute(
            "INSERT INTO reviews (app_id, country, id, rating, updated_at) VALUES (?, ?, ?, 5, ?)",
            (app_id, country, str(i), updated_at),
        )
    return db


def check(db, **overrides):
    return main(env(**overrides), rest_post=rest_fake(db, TOKEN), now=NOW)


def test_an_app_with_a_recent_run_and_a_recent_review_passes(caplog):
    caplog.set_level(logging.INFO, logger="review_triage")
    db = db_with_runs([("389801252", "us", stamp(1), "ok")])
    assert check(db) == EXIT_OK
    assert "all 1 app(s): ingest run within 14 h, newest review within 48 h" in caplog.text


def test_a_last_success_older_than_the_limit_fails_and_names_the_app(caplog):
    caplog.set_level(logging.ERROR, logger="review_triage")
    db = db_with_runs([("389801252", "us", stamp(20), "ok")])
    assert check(db) == EXIT_STALE
    assert "no successful ingest run within 14 hours for: 389801252:us" in caplog.text


def test_an_app_that_never_succeeded_fails(caplog):
    caplog.set_level(logging.ERROR, logger="review_triage")
    db = db_with_runs([])
    assert check(db) == EXIT_STALE
    assert "389801252:us" in caplog.text


def test_failed_runs_do_not_count_as_fresh():
    db = db_with_runs([("389801252", "us", stamp(0.5), "error")])
    assert check(db) == EXIT_STALE


def test_a_recent_success_for_another_country_does_not_cover_this_app():
    db = db_with_runs([("389801252", "gb", stamp(0.5), "ok")])
    assert check(db) == EXIT_STALE


def test_every_app_must_be_fresh_not_just_one(caplog):
    caplog.set_level(logging.ERROR, logger="review_triage")
    db = db_with_runs(
        [("389801252", "us", stamp(1), "ok"), ("111111111", "us", stamp(30), "ok")],
        reviews=[("389801252", "us", stamp(1)), ("111111111", "us", stamp(1))],
    )
    assert check(db, APPS="389801252:us,111111111:us") == EXIT_STALE
    assert "no successful ingest run within 14 hours for: 111111111:us" in caplog.text
    assert "389801252:us" not in caplog.text


def test_a_timestamp_without_a_zone_is_read_as_utc():
    naive = (NOW - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S")
    db = db_with_runs([("389801252", "us", naive, "ok")], reviews=[("389801252", "us", naive)])
    assert check(db) == EXIT_OK


def test_a_green_job_with_a_silent_feed_still_fails(caplog):
    # The job runs every 6 hours and succeeds, but no review has arrived for 60 hours.
    caplog.set_level(logging.ERROR, logger="review_triage")
    db = db_with_runs(
        [("389801252", "us", stamp(1), "ok")],
        reviews=[("389801252", "us", stamp(60))],
    )
    assert check(db) == EXIT_STALE
    assert "no review newer than 48 hours for: 389801252:us" in caplog.text
    assert "no successful ingest run" not in caplog.text


def test_an_app_with_no_reviews_at_all_fails_the_data_check(caplog):
    caplog.set_level(logging.ERROR, logger="review_triage")
    db = db_with_runs([("389801252", "us", stamp(1), "ok")], reviews=[])
    assert check(db) == EXIT_STALE
    assert "no review newer than 48 hours for: 389801252:us" in caplog.text


def test_a_fresh_review_for_another_app_does_not_cover_this_app():
    db = db_with_runs(
        [("389801252", "us", stamp(1), "ok")],
        reviews=[("111111111", "us", stamp(1))],
    )
    assert check(db) == EXIT_STALE


def test_stale_apps_is_empty_when_every_app_is_fresh():
    last = {("389801252", "us"): stamp(2)}
    assert stale_apps([AppRef("389801252", "us")], last, NOW) == []


def test_stale_reviews_is_empty_when_every_app_has_a_recent_review():
    newest = {("389801252", "us"): stamp(2)}
    assert stale_reviews([AppRef("389801252", "us")], newest, NOW) == []


@pytest.mark.parametrize("missing", ["CF_API_TOKEN", "CF_D1_DATABASE_ID"])
def test_missing_settings_are_a_config_error(missing, caplog):
    caplog.set_level(logging.ERROR, logger="review_triage")
    db = db_with_runs([])
    overrides = {missing: ""}
    assert check(db, **overrides) == EXIT_CONFIG
    assert missing in caplog.text


def test_a_malformed_apps_value_is_a_config_error(caplog):
    caplog.set_level(logging.ERROR, logger="review_triage")
    assert check(db_with_runs([]), APPS="nope") == EXIT_CONFIG
    assert "invalid APPS entry" in caplog.text


def test_an_apps_value_with_no_app_is_a_config_error(caplog):
    caplog.set_level(logging.ERROR, logger="review_triage")
    assert check(db_with_runs([]), APPS=" , ") == EXIT_CONFIG
    assert "APPS lists no app" in caplog.text


def db_with_summaries(runs):
    """`runs`: (app_id, country, started_at, summary_json), all successful. One review arrives an hour before NOW."""
    db = new_sqlite_db()
    for app_id, country, started_at, summary in runs:
        db.conn.execute(
            "INSERT INTO runs (app_id, country, started_at, status, summary) VALUES (?, ?, ?, 'ok', ?)",
            (app_id, country, started_at, summary),
        )
    db.conn.execute(
        "INSERT INTO reviews (app_id, country, id, rating, updated_at) VALUES ('389801252', 'us', '0', 5, ?)",
        (stamp(1),),
    )
    return db


def test_a_latest_run_whose_digest_hit_a_model_error_fails(caplog):
    caplog.set_level(logging.ERROR, logger="review_triage")
    db = db_with_summaries([("389801252", "us", stamp(1), '{"digest": {"skipped": "model error: RuntimeError"}}')])
    assert check(db) == EXIT_STALE
    assert "could not build a digest (model error) for: 389801252:us" in caplog.text


def test_a_later_successful_digest_clears_an_earlier_model_error():
    db = db_with_summaries(
        [
            ("389801252", "us", stamp(7), '{"digest": {"skipped": "model error: RuntimeError"}}'),
            ("389801252", "us", stamp(1), '{"digest": {"createdAt": "T", "kept": 5}}'),
        ]
    )
    assert check(db) == EXIT_OK


def test_a_quiet_day_is_not_a_digest_failure():
    db = db_with_summaries(
        [("389801252", "us", stamp(1), '{"digest": {"skipped": "nothing new since the last digest"}}')]
    )
    assert check(db) == EXIT_OK


def test_failed_digests_ignores_an_app_with_no_successful_run():
    assert failed_digests([AppRef("389801252", "us")], {}) == []
