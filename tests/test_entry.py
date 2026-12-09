"""Worker entry point with the Workers runtime replaced by stubs.
It proves the wiring, the per-isolate app cache, and per-app error isolation.
It does not prove the live Cloudflare runtime, which is still unverified (see entry.py)."""

import importlib
import logging
import sys
import types
from types import SimpleNamespace
from typing import Any

import pytest
from helpers import run

from review_triage.infra.llm import ModelConfigError
from review_triage.ingest.rss import FeedError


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
    values = {
        "APPS": "389801252:us,111111111:fr",
        "RUN_TOKEN": "t",
        "CLASSIFY_BATCH": "20",
        "AI_MODEL": "m",
        "LLM_PROVIDER": "gemini",
        "GEMINI_API_KEY": "k",
        "GEMINI_MODEL": "gemini-test",
        "AI": object(),
        "DB": object(),
        **overrides,
    }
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


def test_settings_tolerate_bindings_that_are_not_set(entry):
    # Optional bindings missing from env read as None, so the defaults apply.
    env = SimpleNamespace(APPS="389801252:us", AI=object(), DB=object(), AI_MODEL="m")
    settings = entry._settings(env)
    assert settings.run_token is None
    assert settings.limits.classify_batch == 20


def test_worker_fetch_returns_status_and_text(entry, monkeypatch):
    class Response:
        status = 201

        async def text(self):
            return "payload"

    seen: dict[str, Any] = {}

    async def js_fetch(url, options):
        seen["url"], seen["options"] = url, options
        return Response()

    monkeypatch.setitem(
        sys.modules, "js", SimpleNamespace(fetch=js_fetch, Object=SimpleNamespace(fromEntries=object()))
    )
    monkeypatch.setitem(sys.modules, "pyodide", types.ModuleType("pyodide"))
    monkeypatch.setitem(
        sys.modules,
        "pyodide.ffi",
        SimpleNamespace(to_js=lambda value, dict_converter=None: ("js", value, dict_converter)),
    )
    assert run(entry.worker_fetch("https://itunes.apple.com/x")) == (201, "payload")
    assert seen["url"] == "https://itunes.apple.com/x"
    _, value, _ = seen["options"]
    assert value["headers"]["User-Agent"] == "app-review-triage/0.2"


def test_scheduled_run_visits_every_app_even_when_one_fails(entry, monkeypatch, caplog):
    calls: list[str] = []

    async def fake_pipeline(target, deps, limits):
        calls.append(target.app_id)
        if target.app_id == "389801252":
            raise FeedError("RSS page 1 returned HTTP 400")
        return {"fetched": 0}

    monkeypatch.setattr(entry, "run_pipeline", fake_pipeline)
    worker = entry.Default(None, make_env())
    with caplog.at_level(logging.ERROR, logger="review_triage"):
        run(worker.scheduled(None, make_env(), None))

    assert calls == ["389801252", "111111111"]
    assert "389801252" in caplog.text and "FeedError" in caplog.text


def test_complete_for_gemini_needs_the_secret(entry):
    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        entry._complete_for(make_env(GEMINI_API_KEY=""))


def test_a_missing_provider_falls_back_to_gemini(entry):
    assert callable(entry._complete_for(make_env(LLM_PROVIDER=None)))


def test_complete_for_workers_ai_when_selected(entry):
    assert callable(entry._complete_for(make_env(LLM_PROVIDER="workers_ai")))


def test_complete_for_rejects_an_unknown_provider(entry):
    with pytest.raises(ValueError, match="LLM_PROVIDER"):
        entry._complete_for(make_env(LLM_PROVIDER="openai"))


def test_worker_post_sends_method_headers_and_body(entry, monkeypatch):
    seen: dict[str, Any] = {}

    class Response:
        status = 200

        async def text(self):
            return "body"

    async def js_fetch(url, options):
        seen["url"], seen["options"] = url, options
        return Response()

    monkeypatch.setitem(
        sys.modules, "js", SimpleNamespace(fetch=js_fetch, Object=SimpleNamespace(fromEntries=object()))
    )
    monkeypatch.setitem(sys.modules, "pyodide", types.ModuleType("pyodide"))
    monkeypatch.setitem(
        sys.modules,
        "pyodide.ffi",
        SimpleNamespace(to_js=lambda value, dict_converter=None: ("js", value, dict_converter)),
    )
    assert run(entry.worker_post("https://x", {"h": "1"}, "B")) == (200, "body")
    assert seen["url"] == "https://x"
    _, value, converter = seen["options"]
    assert value == {"method": "POST", "headers": {"h": "1"}, "body": "B"}
    assert converter is not None


def test_scheduled_run_is_skipped_with_a_logged_reason_when_the_key_is_missing(entry, monkeypatch, caplog):
    calls: list[str] = []

    async def fake_pipeline(target, deps, limits):
        calls.append(target.app_id)
        return {}

    monkeypatch.setattr(entry, "run_pipeline", fake_pipeline)
    with caplog.at_level(logging.ERROR, logger="review_triage"):
        run(entry.Default(None, make_env()).scheduled(None, make_env(GEMINI_API_KEY=""), None))
    assert calls == []
    assert "GEMINI_API_KEY" in caplog.text


def test_the_app_still_builds_when_the_key_is_missing(entry):
    worker = entry.Default(None, make_env(GEMINI_API_KEY=""))
    assert run(worker.fetch("REQUEST"))[0] == "handled"


def test_the_lazy_model_reports_a_missing_key_as_a_configuration_error(entry):
    complete = entry._lazy_complete(make_env(GEMINI_API_KEY=""))
    with pytest.raises(ModelConfigError, match="GEMINI_API_KEY"):
        run(complete([{"role": "user", "content": "x"}], 1))


def test_the_lazy_model_calls_the_configured_provider_when_it_is_ready(entry):
    class FakeAI:
        async def run(self, model, inputs):
            return {"response": "ok"}

    complete = entry._lazy_complete(make_env(LLM_PROVIDER="workers_ai", AI=FakeAI()))
    assert run(complete([{"role": "user", "content": "x"}], 1)) == "ok"
