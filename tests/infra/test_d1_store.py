"""D1Store against a fake binding. It checks the SQL and the bound values against the JavaScript-style D1 shape
the code assumes (prepare / bind / all / first / run / batch). It does not prove the live Python binding behaves
the same way. That is still unverified until the first deploy (see store.py)."""

from typing import Any

import pytest
from helpers import review, run

from review_triage.infra.store import D1Store

APP = "389801252"


class FakeStatement:
    def __init__(self, db: "FakeD1", sql: str) -> None:
        self.db = db
        self.sql = sql
        self.params: tuple[Any, ...] = ()

    def bind(self, *params: Any) -> "FakeStatement":
        self.params = params
        return self

    async def all(self) -> dict[str, Any]:
        self.db.record(self)
        return {"results": list(self.db.rows)}

    async def first(self) -> dict[str, Any] | None:
        self.db.record(self)
        return self.db.rows[0] if self.db.rows else None

    async def run(self) -> dict[str, Any]:
        self.db.record(self)
        return {"success": True}


class FakeD1:
    def __init__(self, rows: list[dict[str, Any]] | None = None) -> None:
        self.rows = rows or []
        self.statements: list[tuple[str, tuple[Any, ...]]] = []
        self.batches: list[int] = []

    def record(self, stmt: FakeStatement) -> None:
        self.statements.append((stmt.sql, stmt.params))

    def prepare(self, sql: str) -> FakeStatement:
        return FakeStatement(self, sql)

    async def batch(self, statements: list[FakeStatement]) -> list[dict[str, Any]]:
        self.batches.append(len(statements))
        for stmt in statements:
            self.record(stmt)
        return []


def test_existing_ids_queries_in_chunks_of_fifty_and_binds_every_value():
    db = FakeD1(rows=[{"id": "1"}])
    found = run(D1Store(db).existing_ids(APP, "us", [str(i) for i in range(120)]))
    assert found == {"1"}
    assert len(db.statements) == 3  # 50 + 50 + 20
    sql, params = db.statements[0]
    assert "id IN (?,?" in sql
    assert params[:2] == (APP, "us") and len(params) == 52
    assert params[2] == "0"


def test_existing_ids_makes_no_query_for_an_empty_list():
    db = FakeD1()
    assert run(D1Store(db).existing_ids(APP, "us", [])) == set()
    assert db.statements == []


def test_insert_reviews_is_a_noop_for_an_empty_list():
    db = FakeD1()
    run(D1Store(db).insert_reviews([]))
    assert db.batches == [] and db.statements == []


def test_insert_reviews_batches_in_groups_of_fifty_and_binds_columns_in_order():
    db = FakeD1()
    run(D1Store(db).insert_reviews([review(str(i), "x") for i in range(120)]))
    assert db.batches == [50, 50, 20]
    assert all("INSERT OR IGNORE INTO reviews" in sql for sql, _ in db.statements)
    _, params = db.statements[0]
    assert params == ("0", APP, "us", 1, "1.0", "t0", "x", "a", "2026-12-03T00:00:00Z", 0)


def test_unclassified_passes_limit_and_returns_binding_rows():
    db = FakeD1(rows=[{"id": "1", "appId": APP}])
    assert run(D1Store(db).unclassified(APP, "us", 5)) == [{"id": "1", "appId": APP}]
    assert db.statements[0][1] == (APP, "us", 5)


def test_recent_classified_passes_limit_and_returns_binding_rows():
    db = FakeD1(rows=[{"id": "1", "category": "bug"}])
    assert run(D1Store(db).recent_classified(APP, "us", 7)) == [{"id": "1", "category": "bug"}]
    assert db.statements[0][1] == (APP, "us", 7)


def test_set_classifications_sends_one_batch_of_updates():
    db = FakeD1()
    run(
        D1Store(db).set_classifications(
            APP, "us", [{"id": "1", "value": {"category": "bug", "severity": 3, "reason": "r"}}]
        )
    )
    assert db.batches == [1]
    assert db.statements[0][1] == ("bug", 3, "r", APP, "us", "1")


def test_set_classifications_is_a_noop_for_an_empty_list():
    db = FakeD1()
    run(D1Store(db).set_classifications(APP, "us", []))
    assert db.batches == []


def test_save_digest_binds_the_json_payload_and_counts():
    db = FakeD1()
    run(
        D1Store(db).save_digest(
            {"appId": APP, "country": "us", "createdAt": "T1", "payload": {"themes": []}, "kept": 2, "dropped": 1}
        )
    )
    assert db.statements[0][1] == (APP, "us", "T1", '{"themes": []}', 2, 1)


def test_latest_digest_decodes_the_payload_and_handles_no_row():
    db = FakeD1(rows=[{"created_at": "T1", "payload": '{"themes": []}', "kept": 0, "dropped": 0}])
    assert run(D1Store(db).latest_digest(APP, "us")) == {
        "createdAt": "T1",
        "payload": {"themes": []},
        "kept": 0,
        "dropped": 0,
    }
    assert run(D1Store(FakeD1()).latest_digest(APP, "us")) is None


def test_start_run_fails_loudly_when_the_insert_returns_no_id():
    with pytest.raises(RuntimeError, match="no id"):
        run(D1Store(FakeD1()).start_run(APP, "us", "T1"))
