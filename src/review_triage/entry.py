"""Cloudflare Python Worker entry point.

UNVERIFIED on the live platform. The structure follows Cloudflare's Python Workers docs
(WorkerEntrypoint, asgi, env bindings). Before the first deploy, confirm the import names and the
fetch response API against https://developers.cloudflare.com/workers/languages/python/

Scheduled runs go through the apps one after another, so they share one subrequest budget in a known order.
A failure in one app is logged and does not stop the next app."""

import logging
from collections.abc import Callable
from typing import Any

from workers import WorkerEntrypoint, asgi  # provided by the Python Workers runtime

from review_triage.api import Settings, create_app
from review_triage.app.pipeline import Deps, Target, run_pipeline
from review_triage.config import USER_AGENT
from review_triage.infra.llm import Complete, ModelConfigError, gemini_complete, workers_ai_complete
from review_triage.infra.store import D1Store

_LOG = logging.getLogger("review_triage")
_VARS = ("APPS", "RUN_TOKEN", "CLASSIFY_BATCH", "AI_MODEL")

# One FastAPI app per isolate. Bindings do not change while an isolate lives, so rebuilding the app for every
# request would only spend CPU, and CPU is the tightest budget on the Free plan.
_APP_CACHE: dict[str, Any] = {}


def _settings(env: Any) -> Settings:
    # Workers bindings are attributes on env, not a dict. Copy only the keys this app reads.
    return Settings.from_env({k: getattr(env, k, None) for k in _VARS})


def _gemini_from_env(env: Any) -> Complete:
    key = getattr(env, "GEMINI_API_KEY", None)
    if not key:
        raise ValueError("GEMINI_API_KEY secret is not set")
    return gemini_complete(key, env.GEMINI_MODEL, worker_post)


def _workers_ai_from_env(env: Any) -> Complete:
    return workers_ai_complete(env.AI, env.AI_MODEL)


# Adding a provider means one factory and one line in this table. Nothing else changes.
PROVIDERS: dict[str, Callable[[Any], Complete]] = {
    "gemini": _gemini_from_env,
    "workers_ai": _workers_ai_from_env,
}
DEFAULT_PROVIDER = "gemini"


def _complete_for(env: Any) -> Complete:
    name = getattr(env, "LLM_PROVIDER", None) or DEFAULT_PROVIDER
    factory = PROVIDERS.get(name)
    if factory is None:
        raise ValueError(f"LLM_PROVIDER must be one of {sorted(PROVIDERS)}, got {name!r}")
    return factory(env)


def _lazy_complete(env: Any) -> Complete:
    """Resolves the provider on each call, so a missing key breaks only the routes that call the model.

    Building the app must not fail, because the page and the digest route never call the model."""

    async def complete(messages: list[dict[str, str]], max_tokens: int) -> str:
        try:
            provider = _complete_for(env)
        except ValueError as exc:
            raise ModelConfigError(str(exc)) from exc
        return await provider(messages, max_tokens)

    return complete


def _app_for(env: Any) -> Any:
    if "app" not in _APP_CACHE:
        _APP_CACHE["app"] = create_app(
            _settings(env),
            store_factory=lambda: D1Store(env.DB),
            fetch=worker_fetch,
            complete=_lazy_complete(env),
        )
    return _APP_CACHE["app"]


async def worker_fetch(url: str) -> tuple[int, str]:
    # UNVERIFIED: the runtime fetch response API. The JavaScript fetch exposes .status and .text().
    from js import Object  # noqa: PLC0415 - importable only inside the Workers runtime
    from js import fetch as js_fetch  # noqa: PLC0415 - importable only inside the Workers runtime
    from pyodide.ffi import to_js  # noqa: PLC0415 - importable only inside the Workers runtime

    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    options = to_js({"headers": headers}, dict_converter=Object.fromEntries)
    response = await js_fetch(url, options)
    status: int = response.status
    body: str = await response.text()
    return status, body


async def worker_post(url: str, headers: dict[str, str], body: str) -> tuple[int, str]:
    # UNVERIFIED: the Python runtime's fetch options. The options object is built from a dict with to_js.
    from js import Object  # noqa: PLC0415 - importable only inside the Workers runtime
    from js import fetch as js_fetch  # noqa: PLC0415 - importable only inside the Workers runtime
    from pyodide.ffi import to_js  # noqa: PLC0415 - importable only inside the Workers runtime

    options = to_js({"method": "POST", "headers": headers, "body": body}, dict_converter=Object.fromEntries)
    response = await js_fetch(url, options)
    status: int = response.status
    text: str = await response.text()
    return status, text


class Default(WorkerEntrypoint):  # type: ignore[misc]  # the Workers SDK ships no type stubs, so its base is Any
    async def fetch(self, request: Any) -> Any:
        return await asgi.fetch(_app_for(self.env), request, self.env)

    async def scheduled(self, controller: Any, env: Any, ctx: Any) -> None:
        settings = _settings(env)
        try:
            complete = _complete_for(env)
        except ValueError as exc:
            # A bad provider setting affects every app equally, so none can run.
            # The message names a setting, never a value.
            _LOG.error("scheduled runs skipped: %s", exc)
            return
        store = D1Store(env.DB)
        for ref in settings.apps:
            try:
                await run_pipeline(
                    Target(ref.app_id, ref.country), Deps(store, worker_fetch, complete), settings.limits
                )
            except Exception as exc:
                # Log the type only, the same rule the HTTP layer follows. The other apps still run.
                _LOG.error("scheduled run failed for app %s (%s): %s", ref.app_id, ref.country, type(exc).__name__)
