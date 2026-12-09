"""A D1-shaped binding backed by an in-memory SQLite database that is loaded with the real migrations.
D1 is built on SQLite, so this runs the same SQL text the Worker sends. It is a stand-in, not D1 itself."""

import sqlite3
from pathlib import Path
from typing import Any

MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"


class _Statement:
    def __init__(self, conn: sqlite3.Connection, sql: str) -> None:
        self.conn = conn
        self.sql = sql
        self.params: tuple[Any, ...] = ()

    def bind(self, *params: Any) -> "_Statement":
        self.params = params
        return self

    def _rows(self) -> list[dict[str, Any]]:
        cur = self.conn.execute(self.sql, self.params)
        cols = [d[0] for d in cur.description] if cur.description else []
        return [dict(zip(cols, row, strict=True)) for row in cur.fetchall()]

    async def all(self) -> dict[str, Any]:
        return {"results": self._rows()}

    async def first(self) -> dict[str, Any] | None:
        rows = self._rows()
        return rows[0] if rows else None

    async def run(self) -> dict[str, Any]:
        self.conn.execute(self.sql, self.params)
        self.conn.commit()
        return {"success": True}


class SqliteD1:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def prepare(self, sql: str) -> _Statement:
        return _Statement(self.conn, sql)

    async def batch(self, statements: list[_Statement]) -> list[dict[str, Any]]:
        for stmt in statements:
            self.conn.execute(stmt.sql, stmt.params)
        self.conn.commit()
        return []


def new_sqlite_db() -> SqliteD1:
    conn = sqlite3.connect(":memory:")
    for path in sorted(MIGRATIONS.glob("*.sql")):
        conn.executescript(path.read_text(encoding="utf-8"))
    return SqliteD1(conn)
