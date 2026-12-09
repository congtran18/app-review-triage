"""FastAPI application for the Worker: the page and the digest, with the security headers and the error shape.
The Worker never calls the model and never runs ingest. Those run in the scheduled job (runner.py, ADR-12, ADR-16).
Dependencies are passed in, so the same app runs under uvicorn locally and under the Cloudflare entry point."""

import logging
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import FastAPI, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.datastructures import MutableHeaders
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .app.apps import is_allowed
from .settings import Settings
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


class AppNotAllowedError(Exception):
    """A request named an app that is not in the APPS allowlist."""


def create_app(settings: Settings, store_factory: Callable[[], Any]) -> FastAPI:
    app = FastAPI(title="App Review Triage", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(GuardMiddleware)

    @app.exception_handler(AppNotAllowedError)
    async def _not_allowed(_request: Request, _exc: AppNotAllowedError) -> JSONResponse:
        return JSONResponse({"error": "app is not in the allowlist"}, status_code=403)

    _register_routes(app, settings, store_factory)
    return app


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


def _register_routes(app: FastAPI, settings: Settings, store_factory: Callable[[], Any]) -> None:
    def _require_allowed(app_id: str, country: str) -> None:
        if not is_allowed(settings.apps, app_id, country):
            raise AppNotAllowedError(app_id)

    @app.get("/favicon.ico")
    async def favicon() -> Response:
        # The browser asks for this on every visit. 204 ends the request, and the page needs no icon.
        return Response(status_code=204)

    # HEAD is listed because FastAPI's @app.get does not answer it, and monitors often send HEAD.
    @app.api_route("/", methods=["GET", "HEAD"])
    async def index(app_id: Annotated[str, Query(alias="app")] = "") -> Response:
        # The page shows one app, named in the URL. A bare visit goes to the first allowlisted app instead of
        # showing the 403 that an empty app id would get.
        if app_id or not settings.apps:
            return HTMLResponse(PAGE)
        first = settings.apps[0]
        return RedirectResponse(f"/?app={first.app_id}&country={first.country}", status_code=302)

    @app.api_route("/api/digest", methods=["GET", "HEAD"])
    async def latest_digest(
        app_id: Annotated[str, Query(alias="app")] = "",
        country: Annotated[str, Query()] = "us",
    ) -> JSONResponse:
        _require_allowed(app_id, country)
        digest = await store_factory().latest_digest(app_id, country)
        return JSONResponse({"digest": digest}, headers={"Cache-Control": "public, max-age=300"})
