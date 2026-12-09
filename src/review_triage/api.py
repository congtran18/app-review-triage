"""FastAPI application. Routing, auth, security headers and the error shape live here.
Business logic is in app/ and domain/.
Dependencies are passed in, so the same app runs under uvicorn locally and under the Cloudflare entry point."""

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import Annotated, Any

from fastapi import FastAPI, Header, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .app.apps import AppRef, is_allowed, parse_apps
from .app.auth import is_authorized
from .app.pipeline import Deps, ModelUnavailableError, Target, run_pipeline
from .config import LIMITS, Limits
from .infra.llm import ModelConfigError
from .ingest.rss import FeedError, Fetch
from .web.page import PAGE, SCRIPT_HASH, STYLE_HASH

_LOG = logging.getLogger("review_triage")

# Sent with every response. Inline script and style are allowed by hash, so 'unsafe-inline' is not needed.
SECURITY_HEADERS: dict[str, str] = {
    "Content-Security-Policy": (
        f"default-src 'none'; script-src {SCRIPT_HASH}; style-src {STYLE_HASH}; "
        "connect-src 'self'; base-uri 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
}


MAX_CLASSIFY_BATCH = 50  # keeps one run inside the Free plan's subrequest and CPU budgets


@dataclass(frozen=True)
class Settings:
    apps: list[AppRef]
    run_token: str | None
    limits: Limits = field(default=LIMITS)

    @classmethod
    def from_env(cls, env: Mapping[str, Any]) -> "Settings":
        limits = LIMITS
        if env.get("CLASSIFY_BATCH"):
            batch = int(env["CLASSIFY_BATCH"])
            if not 1 <= batch <= MAX_CLASSIFY_BATCH:
                raise ValueError(f"CLASSIFY_BATCH must be 1..{MAX_CLASSIFY_BATCH}, got {batch}")
            limits = replace(LIMITS, classify_batch=batch)
        token = env.get("RUN_TOKEN") or None
        return cls(apps=parse_apps(env.get("APPS")), run_token=token, limits=limits)


def create_app(
    settings: Settings,
    store_factory: Callable[[], Any],
    fetch: Fetch,
    complete: Callable[..., Any],
) -> FastAPI:
    app = FastAPI(title="App Review Triage", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(GuardMiddleware)
    _register_exception_handlers(app)
    _register_routes(app, settings, store_factory, fetch, complete)
    return app


class AppNotAllowedError(Exception):
    """A request named an app that is not in the APPS allowlist."""


async def _not_allowed(_request: Request, _exc: AppNotAllowedError) -> JSONResponse:
    return JSONResponse({"error": "app is not in the allowlist"}, status_code=403)


async def _feed_unavailable(_request: Request, exc: FeedError) -> JSONResponse:
    # The upstream feed failed. That is a gateway problem, not a server bug, so say so.
    # The message holds the page, status and app id only, never the response body.
    _LOG.error("review feed unavailable: %s", exc)
    return JSONResponse({"error": "review feed unavailable"}, status_code=502)


async def _model_unavailable(_request: Request, _exc: ModelUnavailableError) -> JSONResponse:
    return JSONResponse({"error": "model unavailable"}, status_code=503)


async def _model_config(_request: Request, _exc: ModelConfigError) -> JSONResponse:
    return JSONResponse({"error": "model configuration error"}, status_code=500)


def _register_exception_handlers(app: FastAPI) -> None:
    # One place maps domain errors to HTTP answers. Routes raise; they do not build error responses.
    # Starlette types a handler as taking Exception. Each handler here only ever receives its own class,
    # so the narrower parameter is safe.
    app.add_exception_handler(AppNotAllowedError, _not_allowed)  # type: ignore[arg-type]
    app.add_exception_handler(FeedError, _feed_unavailable)  # type: ignore[arg-type]
    app.add_exception_handler(ModelUnavailableError, _model_unavailable)  # type: ignore[arg-type]
    app.add_exception_handler(ModelConfigError, _model_config)  # type: ignore[arg-type]


class GuardMiddleware:
    """Outermost guard for HTTP. Adds the security headers to every response and turns an unexpected exception
    into a generic JSON 500.

    Pure ASGI on purpose: a BaseHTTPMiddleware-style wrapper adds a task per request, and the Free plan allows
    10 ms of CPU per invocation. Starlette's exception handlers re-raise after responding (verified with
    TestClient), so the message would still reach the runtime and its error log. Catching here keeps it out.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = False

        async def send_with_headers(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                headers = MutableHeaders(scope=message)
                for name, value in SECURITY_HEADERS.items():
                    headers.setdefault(name, value)
            await send(message)

        try:
            await self.app(scope, receive, send_with_headers)
        except Exception as exc:
            # Log the exception type only. Messages and stack traces stay in logs, never in responses.
            _LOG.error("request failed: %s", type(exc).__name__)
            if started:
                raise  # the status line is already sent, so a JSON 500 is no longer possible
            await JSONResponse({"error": "internal error"}, status_code=500)(scope, receive, send_with_headers)


def _register_routes(
    app: FastAPI,
    settings: Settings,
    store_factory: Callable[[], Any],
    fetch: Fetch,
    complete: Callable[..., Any],
) -> None:
    def _require_allowed(app_id: str, country: str) -> None:
        if not is_allowed(settings.apps, app_id, country):
            raise AppNotAllowedError(app_id)

    @app.get("/", response_class=HTMLResponse)
    async def index() -> str:
        return PAGE

    @app.get("/api/digest")
    async def latest_digest(
        app_id: Annotated[str, Query(alias="app")] = "",
        country: Annotated[str, Query()] = "us",
    ) -> JSONResponse:
        _require_allowed(app_id, country)
        digest = await store_factory().latest_digest(app_id, country)
        return JSONResponse({"digest": digest}, headers={"Cache-Control": "public, max-age=300"})

    @app.post("/api/run")
    async def run(
        app_id: Annotated[str, Query(alias="app")] = "",
        country: Annotated[str, Query()] = "us",
        authorization: Annotated[str | None, Header()] = None,
    ) -> JSONResponse:
        if not is_authorized(authorization, settings.run_token):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        _require_allowed(app_id, country)
        deps = Deps(store=store_factory(), fetch=fetch, complete=complete)
        return JSONResponse(await run_pipeline(Target(app_id, country), deps, settings.limits))
