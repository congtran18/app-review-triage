"""Storage behind one interface. MemoryStore backs the tests. D1Store backs the Cloudflare Worker.
Both expose the same async methods, so the pipeline never knows which one it has. The contract tests in
tests/infra/test_store_contract.py run one set of behavior checks against both."""

import json
from collections.abc import Callable
from typing import Any, Protocol


class ReviewStore(Protocol):
    async def existing_ids(self, app_id: str, country: str, ids: list[str]) -> set[str]: ...
    async def insert_reviews(self, reviews: list[dict[str, Any]]) -> None: ...
    async def unclassified(self, app_id: str, country: str, limit: int) -> list[dict[str, Any]]: ...
    async def set_classifications(self, app_id: str, country: str, entries: list[dict[str, Any]]) -> None: ...
    async def recent_classified(self, app_id: str, country: str, limit: int) -> list[dict[str, Any]]: ...
    async def save_digest(self, digest: dict[str, Any]) -> None: ...
    async def latest_digest(self, app_id: str, country: str) -> dict[str, Any] | None: ...
    async def start_run(self, app_id: str, country: str, started_at: str) -> int: ...
    async def finish_run(self, run_id: int, status: str, summary: dict[str, Any]) -> None: ...


class MemoryStore:
    def __init__(self) -> None:
        self.reviews: dict[tuple[str, str, str], dict[str, Any]] = {}
        self.digests: list[dict[str, Any]] = []
        self.runs: list[dict[str, Any]] = []

    async def existing_ids(self, app_id: str, country: str, ids: list[str]) -> set[str]:
        return {i for i in ids if (app_id, country, i) in self.reviews}

    async def insert_reviews(self, reviews: list[dict[str, Any]]) -> None:
        for r in reviews:
            key = (r["appId"], r["country"], r["id"])
            if key not in self.reviews:
                self.reviews[key] = {**r, "category": None, "severity": None, "reason": None}

    def _sorted(self, app_id: str, country: str, keep: Callable[[dict[str, Any]], bool]) -> list[dict[str, Any]]:
        rows = [r for (a, c, _), r in self.reviews.items() if a == app_id and c == country and keep(r)]
        return sorted(rows, key=lambda r: r.get("updatedAt") or "", reverse=True)

    async def unclassified(self, app_id: str, country: str, limit: int) -> list[dict[str, Any]]:
        return self._sorted(app_id, country, lambda r: r["category"] is None)[:limit]

    async def set_classifications(self, app_id: str, country: str, entries: list[dict[str, Any]]) -> None:
        for e in entries:
            row = self.reviews.get((app_id, country, e["id"]))
            if row is not None:
                row.update(e["value"])

    async def recent_classified(self, app_id: str, country: str, limit: int) -> list[dict[str, Any]]:
        return self._sorted(app_id, country, lambda r: r["category"] not in (None, "unclassified"))[:limit]

    async def save_digest(self, digest: dict[str, Any]) -> None:
        self.digests.append(digest)

    async def latest_digest(self, app_id: str, country: str) -> dict[str, Any] | None:
        matches = [d for d in self.digests if d["appId"] == app_id and d["country"] == country]
        return matches[-1] if matches else None

    async def start_run(self, app_id: str, country: str, started_at: str) -> int:
        run_id = len(self.runs) + 1
        self.runs.append(
            {
                "id": run_id,
                "appId": app_id,
                "country": country,
                "startedAt": started_at,
                "status": "running",
                "summary": {},
            }
        )
        return run_id

    async def finish_run(self, run_id: int, status: str, summary: dict[str, Any]) -> None:
        row = next(r for r in self.runs if r["id"] == run_id)
        row.update(status=status, summary=summary)


_REVIEW_INSERT = (
    "INSERT OR IGNORE INTO reviews "
    "(id, app_id, country, rating, version, title, content, author, updated_at, votes) "
    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)
_BATCH_SIZE = 50  # D1 statements per batch and review ids per IN (...) query


def _review_params(r: dict[str, Any]) -> tuple[Any, ...]:
    return (
        r["id"],
        r["appId"],
        r["country"],
        r["rating"],
        r["version"],
        r["title"],
        r["content"],
        r["author"],
        r["updatedAt"],
        r["votes"],
    )


class D1Store:
    """Cloudflare D1 through the Worker's DB binding.

    UNVERIFIED on the live binding: the calls below follow the D1 Worker API as documented for JavaScript
    (prepare / bind / all / batch / run / first). The SQL is exercised against SQLite in the contract tests.
    `db` is the binding object passed in by the entry point."""

    def __init__(self, db: Any) -> None:
        self.db = db

    async def existing_ids(self, app_id: str, country: str, ids: list[str]) -> set[str]:
        found: set[str] = set()
        for i in range(0, len(ids), _BATCH_SIZE):
            chunk = ids[i : i + _BATCH_SIZE]
            marks = ",".join("?" for _ in chunk)
            # Only "?" markers are interpolated. Every value is bound, never formatted into the SQL.
            sql = f"SELECT id FROM reviews WHERE app_id = ? AND country = ? AND id IN ({marks})"  # noqa: S608
            result = await self.db.prepare(sql).bind(app_id, country, *chunk).all()
            found.update(str(row["id"]) for row in result["results"])
        return found

    async def insert_reviews(self, reviews: list[dict[str, Any]]) -> None:
        if not reviews:
            return
        stmts = [self.db.prepare(_REVIEW_INSERT).bind(*_review_params(r)) for r in reviews]
        for i in range(0, len(stmts), _BATCH_SIZE):
            await self.db.batch(stmts[i : i + _BATCH_SIZE])

    async def unclassified(self, app_id: str, country: str, limit: int) -> list[dict[str, Any]]:
        result = (
            await self.db.prepare(
                "SELECT id, app_id AS appId, country, rating, version, title, content, updated_at AS updatedAt "
                "FROM reviews WHERE app_id = ? AND country = ? AND category IS NULL "
                "ORDER BY updated_at DESC LIMIT ?"
            )
            .bind(app_id, country, limit)
            .all()
        )
        return list(result["results"])

    async def set_classifications(self, app_id: str, country: str, entries: list[dict[str, Any]]) -> None:
        if not entries:
            return
        sql = "UPDATE reviews SET category = ?, severity = ?, reason = ? WHERE app_id = ? AND country = ? AND id = ?"
        stmts = [
            self.db.prepare(sql).bind(
                e["value"]["category"], e["value"]["severity"], e["value"]["reason"], app_id, country, e["id"]
            )
            for e in entries
        ]
        await self.db.batch(stmts)

    async def recent_classified(self, app_id: str, country: str, limit: int) -> list[dict[str, Any]]:
        result = (
            await self.db.prepare(
                "SELECT id, app_id AS appId, country, rating, version, title, content, updated_at AS updatedAt, "
                "category, severity, reason FROM reviews "
                "WHERE app_id = ? AND country = ? AND category IS NOT NULL AND category != 'unclassified' "
                "ORDER BY updated_at DESC LIMIT ?"
            )
            .bind(app_id, country, limit)
            .all()
        )
        return list(result["results"])

    async def save_digest(self, digest: dict[str, Any]) -> None:
        await (
            self.db.prepare(
                "INSERT INTO digests (app_id, country, created_at, payload, kept, dropped) VALUES (?, ?, ?, ?, ?, ?)"
            )
            .bind(
                digest["appId"],
                digest["country"],
                digest["createdAt"],
                json.dumps(digest["payload"]),
                digest["kept"],
                digest["dropped"],
            )
            .run()
        )

    async def latest_digest(self, app_id: str, country: str) -> dict[str, Any] | None:
        row = (
            await self.db.prepare(
                "SELECT created_at, payload, kept, dropped FROM digests "
                "WHERE app_id = ? AND country = ? ORDER BY id DESC LIMIT 1"
            )
            .bind(app_id, country)
            .first()
        )
        if not row:
            return None
        return {
            "createdAt": row["created_at"],
            "payload": json.loads(row["payload"]),
            "kept": row["kept"],
            "dropped": row["dropped"],
        }

    async def start_run(self, app_id: str, country: str, started_at: str) -> int:
        row = (
            await self.db.prepare(
                "INSERT INTO runs (app_id, country, started_at, status, summary) "
                "VALUES (?, ?, ?, 'running', '{}') RETURNING id"
            )
            .bind(app_id, country, started_at)
            .first()
        )
        if not row:
            raise RuntimeError("run insert returned no id")
        return int(row["id"])

    async def finish_run(self, run_id: int, status: str, summary: dict[str, Any]) -> None:
        await (
            self.db.prepare("UPDATE runs SET status = ?, summary = ? WHERE id = ?")
            .bind(status, json.dumps(summary, sort_keys=True), run_id)
            .run()
        )
