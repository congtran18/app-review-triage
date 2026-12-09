"""Cloudflare Python Worker entry point. It serves the page and the digest, and it holds no secrets (ADR-16).

Classification and the digest build run in the scheduled ingest job on GitHub Actions (runner.py, ADR-12), because
Apple's feed refuses requests from the Worker (ADR-11). The page and digest routes were deployed and answered HTTP 200
on 2026-12-09. The import names follow Cloudflare's Python Workers docs (WorkerEntrypoint, asgi, env bindings).
Confirm them against https://developers.cloudflare.com/workers/languages/python/ when the runtime changes."""

from typing import Any

from workers import WorkerEntrypoint, asgi  # provided by the Python Workers runtime

from review_triage.api import create_app
from review_triage.infra.store import D1Store
from review_triage.settings import Settings

# One FastAPI app per isolate. Bindings do not change while an isolate lives, so rebuilding the app for every
# request would only spend CPU, and CPU is the tightest budget on the Free plan.
_APP_CACHE: dict[str, Any] = {}


def _app_for(env: Any) -> Any:
    if "app" not in _APP_CACHE:
        # Workers bindings are attributes on env, not a dict. The Worker reads one setting: the allowlist.
        settings = Settings.from_env({"APPS": getattr(env, "APPS", None)})
        _APP_CACHE["app"] = create_app(settings, store_factory=lambda: D1Store(env.DB))
    return _APP_CACHE["app"]


class Default(WorkerEntrypoint):  # type: ignore[misc]  # the Workers SDK ships no type stubs, so its base is Any
    async def fetch(self, request: Any) -> Any:
        return await asgi.fetch(_app_for(self.env), request, self.env)
