"""D1 through the Cloudflare REST API, for the scheduled ingest job that runs on GitHub Actions.

The Worker reaches D1 through its binding. The ingest job runs outside Cloudflare, so it reaches the same database
through `POST /accounts/{account}/d1/database/{database}/query`. This module gives that call the same surface as the
binding (prepare, bind, all, first, run, batch), so D1Store runs unchanged on either one.

Documented on 2026-12-09 (Query D1 Database): `batch` runs several statements in one request, and each result comes
back in order. The reference types `params` as strings. This code sends numbers and null as JSON values, which the
docs do not show. Checked live on 2026-12-09: manual ingest runs wrote reviews, runs and digests through this path
(run 48221044791). A rejected parameter would fail the run with its error code, and nothing is written."""

import asyncio
import json
from collections.abc import Sequence
from typing import Any

from review_triage.infra.llm import Post, Sleep

D1_QUERY_URL = "https://api.cloudflare.com/client/v4/accounts/{account}/d1/database/{database}/query"
# Same policy as the model adapter: the first attempt plus one retry per delay. Only transient statuses retry.
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
BACKOFF_S = (1.0, 2.0)


class D1RestError(RuntimeError):
    """D1 refused the call. The message holds the HTTP status and the API error codes only: never the SQL,
    the parameters, or the token."""


class RestStatement:
    def __init__(self, db: "RestDatabase", sql: str) -> None:
        self.db = db
        self.sql = sql
        self.params: list[Any] = []

    def bind(self, *params: Any) -> "RestStatement":
        self.params = list(params)
        return self

    def request(self) -> dict[str, Any]:
        return {"sql": self.sql, "params": self.params}

    async def all(self) -> dict[str, Any]:
        (result,) = await self.db.send(self.request())
        return result

    async def first(self) -> dict[str, Any] | None:
        rows = (await self.all())["results"]
        return rows[0] if rows else None

    async def run(self) -> dict[str, Any]:
        return await self.all()


class RestDatabase:
    """The binding surface over REST. `post` is the injected transport: (url, headers, body) -> (status, text)."""

    def __init__(
        self,
        account_id: str,
        database_id: str,
        api_token: str,
        post: Post,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self.url = D1_QUERY_URL.format(account=account_id, database=database_id)
        self.headers = {"Authorization": f"Bearer {api_token}", "Content-Type": "application/json"}
        self.post = post
        self.sleep = sleep

    def prepare(self, sql: str) -> RestStatement:
        return RestStatement(self, sql)

    async def batch(self, statements: Sequence[RestStatement]) -> list[dict[str, Any]]:
        return await self.send({"batch": [s.request() for s in statements]})

    async def send(self, body: dict[str, Any]) -> list[dict[str, Any]]:
        """One API call. Returns one result per statement, in order.

        Retries transient statuses and transport errors (a timeout or a reset) with the same backoff. A transport
        error that outlasts the budget is raised as D1RestError, carrying only the exception type name."""
        data = json.dumps(body)
        last = len(BACKOFF_S)
        for attempt in range(last + 1):
            try:
                status, text = await self.post(self.url, self.headers, data)
            except Exception as exc:
                if attempt == last:
                    raise D1RestError(f"D1 REST transport error: {type(exc).__name__}") from exc
                await self.sleep(BACKOFF_S[attempt])
                continue
            if status in RETRY_STATUSES and attempt < last:
                await self.sleep(BACKOFF_S[attempt])
                continue
            return _results(status, text)
        raise AssertionError("unreachable: the loop always returns or raises")  # pragma: no cover


def _results(status: int, text: str) -> list[dict[str, Any]]:
    try:
        payload = json.loads(text)
    except ValueError:
        payload = None
    ok = status == 200 and isinstance(payload, dict) and payload.get("success") is True
    results = payload.get("result") if isinstance(payload, dict) else None
    if not ok or not isinstance(results, list) or any(not _statement_ok(r) for r in results):
        raise D1RestError(f"D1 REST call failed: HTTP {status}, error codes {_error_codes(payload)}")
    return results


def _statement_ok(result: object) -> bool:
    return isinstance(result, dict) and result.get("success") is True


def _error_codes(payload: object) -> list[object]:
    if not isinstance(payload, dict):
        return []
    errors = payload.get("errors") or []
    return [e.get("code") for e in errors if isinstance(e, dict)]
