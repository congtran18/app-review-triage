"""Route checks that never touch storage or the network: the page, the digest, the allowlist, the security headers,
and the error shape. The Worker has no write route (ADR-16), so there is nothing here that runs the pipeline."""

import base64
import hashlib

import pytest
from fastapi.testclient import TestClient
from helpers import run

from review_triage.api import GuardMiddleware, create_app
from review_triage.app.apps import parse_apps
from review_triage.infra.store import MemoryStore
from review_triage.settings import Settings
from review_triage.web.page import PAGE


def _client(store_factory=MemoryStore, apps="389801252:us"):
    return TestClient(create_app(Settings(apps=parse_apps(apps)), store_factory=store_factory))


def test_index_serves_the_html_page():
    res = _client().get("/", params={"app": "389801252"})
    assert res.status_code == 200
    assert "text/html" in res.headers["content-type"]
    assert "App Review Triage" in res.text


def test_a_bare_index_redirects_to_the_first_allowlisted_app():
    res = _client(apps="389801252:us,123456789:gb").get("/", follow_redirects=False)
    assert res.status_code == 302
    assert res.headers["location"] == "/?app=389801252&country=us"


def test_head_gets_the_same_status_as_get_for_the_page_and_the_digest():
    client = _client()
    assert client.head("/", params={"app": "389801252"}).status_code == 200
    assert client.head("/api/digest", params={"app": "389801252", "country": "us"}).status_code == 200
    assert client.head("/api/digest", params={"app": "111111111", "country": "us"}).status_code == 403


def test_the_favicon_request_gets_an_empty_no_content_answer():
    res = _client().get("/favicon.ico")
    assert res.status_code == 204
    assert res.content == b""


def test_a_bare_index_with_an_empty_allowlist_serves_the_page_without_redirect():
    res = _client(apps="").get("/", follow_redirects=False)
    assert res.status_code == 200
    assert "App Review Triage" in res.text


def test_digest_refuses_apps_outside_the_allowlist():
    res = _client().get("/api/digest", params={"app": "111111111", "country": "us"})
    assert res.status_code == 403
    assert res.json() == {"error": "app is not in the allowlist"}


def test_digest_refuses_a_missing_app_parameter():
    assert _client().get("/api/digest").status_code == 403


def test_digest_returns_null_when_nothing_has_been_saved_yet():
    res = _client().get("/api/digest", params={"app": "389801252", "country": "us"})
    assert res.status_code == 200
    assert res.json() == {"digest": None}


def test_the_old_run_route_is_gone():
    # The manual run lived on the Worker and needed two secrets. The scheduled job replaces it (ADR-16).
    res = _client().post("/api/run", params={"app": "389801252", "country": "us"})
    assert res.status_code == 404


def test_unknown_routes_return_404():
    assert _client().get("/nope").status_code == 404


def test_unexpected_exception_becomes_a_generic_500_without_details():
    class Exploding(MemoryStore):
        async def latest_digest(self, app_id, country):
            raise RuntimeError("secret internal detail")

    client = TestClient(  # default client: if the error were re-raised, this test would fail
        create_app(Settings(apps=parse_apps("389801252:us")), Exploding),
    )
    res = client.get("/api/digest", params={"app": "389801252", "country": "us"})
    assert res.status_code == 500
    assert res.json() == {"error": "internal error"}
    assert "secret" not in res.text


def test_every_response_carries_the_security_headers():
    res = _client().get("/", follow_redirects=False)
    assert res.headers["x-content-type-options"] == "nosniff"
    assert res.headers["x-frame-options"] == "DENY"
    assert res.headers["referrer-policy"] == "no-referrer"
    assert "default-src 'none'" in res.headers["content-security-policy"]


def test_the_digest_response_allows_a_short_shared_cache():
    res = _client().get("/api/digest", params={"app": "389801252", "country": "us"})
    assert res.headers["cache-control"] == "public, max-age=300"


def test_the_page_keeps_one_hashed_script_and_style_and_no_html_sinks():
    # The CSP hashes cover one <script> and one <style> block. Inline style attributes would need 'unsafe-hashes'
    # or 'unsafe-inline', and innerHTML would put review text in the DOM as markup.
    assert PAGE.count("<script>") == 1
    assert PAGE.count("<style>") == 1
    assert 'style="' not in PAGE
    assert "innerHTML" not in PAGE


def test_csp_hashes_match_the_inline_script_and_style_in_the_served_page():
    client = _client()
    html = client.get("/", params={"app": "389801252"}).text
    csp = client.get("/", params={"app": "389801252"}).headers["content-security-policy"]
    assert "unsafe-inline" not in csp
    for block in (html.split("<script>")[1].split("</script>")[0], html.split("<style>")[1].split("</style>")[0]):
        digest = base64.b64encode(hashlib.sha256(block.encode("utf-8")).digest()).decode("ascii")
        assert f"'sha256-{digest}'" in csp


def test_guard_passes_non_http_scopes_through_unchanged():
    seen: list[str] = []

    async def inner(scope, receive, send):
        seen.append(scope["type"])

    run(GuardMiddleware(inner)({"type": "lifespan"}, None, None))
    assert seen == ["lifespan"]


def test_an_error_after_the_response_started_is_re_raised_not_masked():
    async def inner(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        raise RuntimeError("mid-stream")

    async def send(_message):
        return None

    with pytest.raises(RuntimeError, match="mid-stream"):
        run(GuardMiddleware(inner)({"type": "http"}, None, send))
