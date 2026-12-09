"""The REST binding against the same SQLite database the contract tests use. The fake answers in the documented
envelope, so these tests cover the request shape, the batch form, retries, and every error path."""

import json

import pytest
from helpers import run
from sqlite_d1 import FakeD1Rest, new_sqlite_db, rest_fake

from review_triage.infra.d1_rest import D1_QUERY_URL, D1RestError, RestDatabase

TOKEN = "test-token-not-real"  # noqa: S105 - a placeholder, not a credential
ACCOUNT = "acct123"
DATABASE = "db-uuid"


def rest(fake, sleeps=None, flaky=()):
    """A RestDatabase on the fake. `flaky` is a list of HTTP statuses returned before the fake answers."""
    pending = list(flaky)
    delays = [] if sleeps is None else sleeps

    async def post(url, headers, body):
        if pending:
            return pending.pop(0), "{}"
        return await fake(url, headers, body)

    async def sleep(seconds):
        delays.append(seconds)

    return RestDatabase(ACCOUNT, DATABASE, TOKEN, post, sleep=sleep)


def fresh_fake():
    db = new_sqlite_db()
    db.conn.execute(
        "INSERT INTO runs (app_id, country, started_at, status, summary) VALUES ('1', 'us', 'T', 'ok', '{}')"
    )
    return rest_fake(db, TOKEN)


def test_select_returns_rows_as_objects():
    fake = fresh_fake()
    result = run(rest(fake).prepare("SELECT app_id, status FROM runs WHERE id = ?").bind(1).all())
    assert result["results"] == [{"app_id": "1", "status": "ok"}]


def test_first_returns_none_when_no_row_matches():
    fake = fresh_fake()
    assert run(rest(fake).prepare("SELECT id FROM runs WHERE id = ?").bind(99).first()) is None


def test_insert_returning_id_reads_the_row_back():
    fake = fresh_fake()
    row = run(
        rest(fake)
        .prepare(
            "INSERT INTO runs (app_id, country, started_at, status, summary) "
            "VALUES (?, ?, ?, 'running', '{}') RETURNING id"
        )
        .bind("2", "gb", "T2")
        .first()
    )
    assert isinstance(row["id"], int)


def test_run_returns_the_envelope_result_for_one_statement():
    fake = fresh_fake()
    result = run(rest(fake).prepare("UPDATE runs SET status = ? WHERE id = ?").bind("ok", 1).run())
    assert result["success"] is True


def test_batch_sends_many_statements_in_one_request():
    fake = fresh_fake()
    db = rest(fake)
    insert = "INSERT INTO runs (app_id, country, started_at, status, summary) VALUES (?, 'us', 'T', 'ok', '{}')"
    stmts = [db.prepare(insert).bind(str(i)) for i in range(3)]
    results = run(db.batch(stmts))
    assert len(results) == 3
    assert len(fake.calls) == 1
    assert [s["params"] for s in fake.calls[0]["body"]["batch"]] == [["0"], ["1"], ["2"]]


def test_request_goes_to_the_account_database_url_with_the_bearer_token():
    fake = fresh_fake()
    run(rest(fake).prepare("SELECT 1 AS one").all())
    call = fake.calls[0]
    assert call["url"] == D1_QUERY_URL.format(account=ACCOUNT, database=DATABASE)
    assert call["headers"]["Authorization"] == f"Bearer {TOKEN}"
    assert call["body"] == {"sql": "SELECT 1 AS one", "params": []}


def test_a_429_is_retried_once_after_one_second():
    fake = fresh_fake()
    delays: list[float] = []
    result = run(rest(fake, sleeps=delays, flaky=[429]).prepare("SELECT 1 AS one").all())
    assert result["results"] == [{"one": 1}]
    assert delays == [1.0]
    assert len(fake.calls) == 1, "the flaky replies never reached the fake, so only the final try is recorded"


def test_retry_budget_runs_out_on_repeated_503():
    fake = fresh_fake()
    delays: list[float] = []
    with pytest.raises(D1RestError, match="HTTP 503"):
        run(rest(fake, sleeps=delays, flaky=[503, 503, 503]).prepare("SELECT 1").all())
    assert delays == [1.0, 2.0]


def test_a_client_error_is_not_retried_and_leaks_no_token():
    fake = fresh_fake()
    delays: list[float] = []
    with pytest.raises(D1RestError) as info:
        run(rest(fake, sleeps=delays, flaky=[401]).prepare("SELECT 1").all())
    assert delays == []
    assert "HTTP 401" in str(info.value)
    assert TOKEN not in str(info.value)


def test_a_failed_statement_reports_its_error_code_and_not_the_sql():
    fake = fresh_fake()
    with pytest.raises(D1RestError) as info:
        run(rest(fake).prepare("SELECT secret_column_name FROM no_such_table").all())
    assert "7500" in str(info.value)
    assert "secret_column_name" not in str(info.value)


def test_a_failed_batch_rolls_back_every_statement():
    fake = fresh_fake()
    db = rest(fake)
    stmts = [
        db.prepare(
            "INSERT INTO runs (app_id, country, started_at, status, summary) VALUES ('9', 'us', 'T', 'ok', '{}')"
        ),
        db.prepare("INSERT INTO no_such_table VALUES (1)"),
    ]
    with pytest.raises(D1RestError):
        run(db.batch(stmts))
    count = fake.conn.execute("SELECT COUNT(*) FROM runs WHERE app_id = '9'").fetchone()[0]
    assert count == 0


def test_a_200_that_is_not_json_is_an_error():
    async def post(url, headers, body):
        return 200, "<html>proxy page</html>"

    with pytest.raises(D1RestError, match="HTTP 200"):
        run(RestDatabase(ACCOUNT, DATABASE, TOKEN, post).prepare("SELECT 1").all())


def test_a_200_with_success_false_is_an_error():
    async def post(url, headers, body):
        return 200, json.dumps({"success": False, "errors": [{"code": 7003, "message": "x"}], "result": None})

    with pytest.raises(D1RestError, match="error codes \\[7003\\]"):
        run(RestDatabase(ACCOUNT, DATABASE, TOKEN, post).prepare("SELECT 1").all())


def test_a_200_without_a_result_list_is_an_error():
    async def post(url, headers, body):
        return 200, json.dumps({"success": True, "result": None})

    with pytest.raises(D1RestError):
        run(RestDatabase(ACCOUNT, DATABASE, TOKEN, post).prepare("SELECT 1").all())


def test_a_statement_marked_failed_inside_a_successful_envelope_is_an_error():
    async def post(url, headers, body):
        return 200, json.dumps({"success": True, "result": [{"success": False, "results": []}]})

    with pytest.raises(D1RestError):
        run(RestDatabase(ACCOUNT, DATABASE, TOKEN, post).prepare("SELECT 1").all())


def test_error_codes_are_empty_when_the_body_is_not_an_object():
    async def post(url, headers, body):
        return 500, "[1, 2]"

    with pytest.raises(D1RestError, match="error codes \\[\\]"):
        run(RestDatabase(ACCOUNT, DATABASE, TOKEN, post, sleep=_no_sleep).prepare("SELECT 1").all())


def test_error_codes_skip_entries_that_are_not_objects():
    async def post(url, headers, body):
        return 400, json.dumps({"success": False, "errors": ["text", {"code": 5}], "result": None})

    with pytest.raises(D1RestError, match="error codes \\[5\\]"):
        run(RestDatabase(ACCOUNT, DATABASE, TOKEN, post).prepare("SELECT 1").all())


def test_error_codes_tolerate_a_null_error_list():
    async def post(url, headers, body):
        return 400, json.dumps({"success": False, "errors": None, "result": None})

    with pytest.raises(D1RestError, match="error codes \\[\\]"):
        run(RestDatabase(ACCOUNT, DATABASE, TOKEN, post).prepare("SELECT 1").all())


async def _no_sleep(seconds):
    return None


def test_the_fake_rejects_a_wrong_token():
    fake = FakeD1Rest(new_sqlite_db().conn, token="other")
    with pytest.raises(D1RestError, match="HTTP 401"):
        run(RestDatabase(ACCOUNT, DATABASE, TOKEN, fake).prepare("SELECT 1").all())


def test_a_transport_error_is_retried_once_then_the_call_succeeds():
    fake = fresh_fake()
    delays: list[float] = []
    calls = {"n": 0}

    async def flaky_then_fake(url, headers, body):
        calls["n"] += 1
        if calls["n"] == 1:
            raise TimeoutError("read timed out")
        return await fake(url, headers, body)

    result = run(
        RestDatabase(ACCOUNT, DATABASE, TOKEN, flaky_then_fake, sleep=_recorder(delays))
        .prepare("SELECT 1 AS one")
        .all()
    )
    assert result["results"] == [{"one": 1}]
    assert delays == [1.0]


def test_a_transport_error_that_outlasts_the_budget_names_the_type_only():
    delays: list[float] = []

    async def always_down(url, headers, body):
        raise ConnectionResetError("peer reset with a secret-looking detail")

    with pytest.raises(D1RestError, match="ConnectionResetError") as info:
        run(RestDatabase(ACCOUNT, DATABASE, TOKEN, always_down, sleep=_recorder(delays)).prepare("SELECT 1").all())
    assert delays == [1.0, 2.0]
    assert "secret-looking" not in str(info.value)


def _recorder(delays):
    async def sleep(seconds):
        delays.append(seconds)

    return sleep
