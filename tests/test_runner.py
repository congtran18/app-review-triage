"""The scheduled ingest job, end to end with fakes: the D1 REST API answered by SQLite, the feed answered by fixtures,
and the model answered by StubModel. No network."""

import asyncio
import json
import logging
from dataclasses import replace

import pytest
from helpers import StubModel, paged_fetch, review
from sqlite_d1 import new_sqlite_db, rest_fake

from review_triage.app.apps import AppRef
from review_triage.config import LIMITS
from review_triage.infra.store import MemoryStore
from review_triage.runner import EXIT_CONFIG, EXIT_FAILED, EXIT_OK, main, run_all
from review_triage.settings import Settings

TOKEN = "cf-token-marker"  # noqa: S105 - a placeholder, not a credential
GEMINI = "gemini-key-marker"
FEED = [
    review("1", "Crashes every time I open the camera."),
    review("2", "Please add dark mode.", rating=3),
]
PAGES = [FEED]
FAST = replace(LIMITS, feed_delay_s=0.0, classify_interval_s=0.0)


@pytest.fixture(autouse=True)
def no_pauses(monkeypatch):
    # main() builds its limits from the environment, so patch the module-level defaults it reads.
    monkeypatch.setattr("review_triage.settings.LIMITS", FAST)


def full_env(**overrides):
    env = {
        "APPS": "389801252:us",
        "GEMINI_API_KEY": GEMINI,
        "GEMINI_MODEL": "gemini-3.5-flash-lite",
        "CF_ACCOUNT_ID": "acct",
        "CF_D1_DATABASE_ID": "db-id",
        "CF_API_TOKEN": TOKEN,
    }
    env.update(overrides)
    return env


def interactions_post(model):
    """Answers the Gemini Interactions request shape by asking the stub model for the reply text."""

    async def post(url, headers, body):
        request = json.loads(body)
        messages = [
            {"role": "system", "content": request["system_instruction"]},
            {"role": "user", "content": request["input"]},
        ]
        text = await model(messages, request["generation_config"]["max_output_tokens"])
        return 200, json.dumps({"steps": [{"type": "model_output", "content": [{"type": "text", "text": text}]}]})

    return post


def failing_feed_for(app_id):
    """Serves the fixture pages for every app except `app_id`, whose feed answers 403."""
    ok = paged_fetch(PAGES)

    async def fetch(url):
        if f"id={app_id}" in url:
            return 403, ""
        return await ok(url)

    return fetch


def test_missing_settings_are_named_and_the_job_does_not_start(caplog):
    caplog.set_level(logging.ERROR, logger="review_triage")
    code = main({"APPS": "389801252:us"})
    assert code == EXIT_CONFIG
    message = caplog.text
    assert "GEMINI_API_KEY" in message and "CF_API_TOKEN" in message
    assert "APPS" not in message.split("missing settings:")[1]


def test_a_blank_apps_value_is_a_config_error(caplog):
    caplog.set_level(logging.ERROR, logger="review_triage")
    assert main(full_env(APPS=" , ")) == EXIT_CONFIG
    assert "APPS lists no app" in caplog.text


def test_a_malformed_apps_entry_is_a_config_error(caplog):
    caplog.set_level(logging.ERROR, logger="review_triage")
    assert main(full_env(APPS="not-an-id")) == EXIT_CONFIG
    assert "invalid APPS entry" in caplog.text


def test_an_out_of_range_classify_batch_is_a_config_error(caplog):
    caplog.set_level(logging.ERROR, logger="review_triage")
    assert main(full_env(CLASSIFY_BATCH="500")) == EXIT_CONFIG
    assert "CLASSIFY_BATCH" in caplog.text


def test_a_successful_run_writes_reviews_and_a_run_row_through_rest(caplog):
    caplog.set_level(logging.INFO, logger="review_triage")
    db = new_sqlite_db()
    code = main(
        full_env(),
        rest_post=rest_fake(db, TOKEN),
        fetch=paged_fetch(PAGES),
        model_post=interactions_post(StubModel()),
    )
    assert code == EXIT_OK
    assert db.conn.execute("SELECT COUNT(*) FROM reviews").fetchone()[0] == 2
    assert db.conn.execute("SELECT status FROM runs").fetchall() == [("ok",)]
    assert "ingest finished" not in caplog.text


def test_one_failing_app_does_not_stop_the_next_and_the_job_exits_1(caplog):
    caplog.set_level(logging.INFO, logger="review_triage")
    db = new_sqlite_db()
    code = main(
        full_env(APPS="111111111:us,389801252:us"),
        rest_post=rest_fake(db, TOKEN),
        fetch=failing_feed_for("111111111"),
        model_post=interactions_post(StubModel()),
    )
    assert code == EXIT_FAILED
    rows = db.conn.execute("SELECT app_id, status FROM runs ORDER BY id").fetchall()
    assert rows == [("111111111", "error"), ("389801252", "ok")]
    assert "ingest finished with failed apps: 111111111:us" in caplog.text
    assert "ingest failed for app 111111111 (us): FeedError" in caplog.text


def test_secret_values_never_reach_the_log(caplog):
    caplog.set_level(logging.INFO, logger="review_triage")
    db = new_sqlite_db()
    main(
        full_env(APPS="111111111:us"),
        rest_post=rest_fake(db, TOKEN),
        fetch=failing_feed_for("111111111"),
        model_post=interactions_post(StubModel()),
    )
    assert TOKEN not in caplog.text
    assert GEMINI not in caplog.text


def test_run_all_returns_each_failed_app_and_keeps_going():
    store = MemoryStore()
    settings = Settings(apps=[AppRef("111111111", "us"), AppRef("389801252", "us")], limits=FAST)
    failed = _run(run_all(settings, store, failing_feed_for("111111111"), StubModel()))
    assert failed == ["111111111:us"]
    assert [r["status"] for r in store.runs] == ["error", "ok"]


def test_run_all_with_no_failures_returns_an_empty_list():
    settings = Settings(apps=[AppRef("389801252", "us")], limits=FAST)
    assert _run(run_all(settings, MemoryStore(), paged_fetch(PAGES), StubModel())) == []


def _run(coro):
    return asyncio.run(coro)


@pytest.mark.parametrize("missing", ["CF_D1_DATABASE_ID", "GEMINI_MODEL"])
def test_each_required_setting_is_checked(missing, caplog):
    caplog.set_level(logging.ERROR, logger="review_triage")
    env = full_env()
    del env[missing]
    assert main(env) == EXIT_CONFIG
    assert missing in caplog.text


def test_the_fake_rest_is_wired_with_the_same_token_the_job_sends():
    db = new_sqlite_db()
    fake = rest_fake(db, TOKEN)
    main(
        full_env(APPS="389801252:us"),
        rest_post=fake,
        fetch=paged_fetch(PAGES),
        model_post=interactions_post(StubModel()),
    )
    assert fake.calls
    assert all(c["headers"]["Authorization"] == f"Bearer {TOKEN}" for c in fake.calls)
