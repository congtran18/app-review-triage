"""Worker entry point with the Workers runtime replaced by stubs. It proves the wiring, the per-isolate app
cache, and that the Worker builds its allowlist from APPS alone. It does not prove the live Cloudflare runtime
(see entry.py)."""

import importlib
import sys
import types
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from helpers import run


@pytest.fixture
def entry(monkeypatch: pytest.MonkeyPatch) -> Any:
    workers = types.ModuleType("workers")

    class WorkerEntrypoint:
        def __init__(self, ctx: Any = None, env: Any = None) -> None:
            self.ctx = ctx
            self.env = env

    asgi = SimpleNamespace(calls=[])

    async def asgi_fetch(app: Any, request: Any, env: Any) -> tuple[str, Any, Any]:
        asgi.calls.append(app)
        return ("handled", request, env)

    asgi.fetch = asgi_fetch
    workers.WorkerEntrypoint = WorkerEntrypoint
    workers.asgi = asgi
    monkeypatch.setitem(sys.modules, "workers", workers)
    # Import fresh so the module binds to these stubs, and let monkeypatch remove it afterwards.
    monkeypatch.delitem(sys.modules, "review_triage.entry", raising=False)
    return importlib.import_module("review_triage.entry")


def make_env(**overrides: Any) -> SimpleNamespace:
    values = {"APPS": "389801252:us,111111111:fr", "DB": object(), **overrides}
    return SimpleNamespace(**values)


def test_fetch_hands_the_request_to_the_asgi_app(entry):
    env = make_env()
    worker = entry.Default(None, env)
    assert run(worker.fetch("REQUEST")) == ("handled", "REQUEST", env)


def test_the_fastapi_app_is_built_once_and_reused_across_requests(entry):
    worker = entry.Default(None, make_env())
    run(worker.fetch("first"))
    run(worker.fetch("second"))
    built = sys.modules["workers"].asgi.calls
    assert len(built) == 2 and built[0] is built[1]


def test_the_allowlist_comes_from_apps_and_nothing_else(entry):
    # A Worker with no APPS binding serves an empty allowlist: every app is refused, and the database is never touched.
    app = entry._app_for(SimpleNamespace(DB=object()))
    res = TestClient(app).get("/api/digest", params={"app": "389801252", "country": "us"})
    assert res.status_code == 403
