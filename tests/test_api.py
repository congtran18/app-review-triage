"""Route checks that never touch storage or the network: routing, allowlist, auth, and error shape."""

import base64
import hashlib
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from helpers import StubModel, paged_fetch, review, run

from review_triage.api import GuardMiddleware, Settings, create_app
from review_triage.app.apps import parse_apps
from review_triage.config import LIMITS
from review_triage.infra.llm import ModelConfigError
from review_triage.infra.store import MemoryStore


def _client(store_factory=MemoryStore, token="tok", apps="389801252:us"):
    settings = Settings(apps=parse_apps(apps), run_token=token, limits=replace(LIMITS, classify_interval_s=0.0))
    app = create_app(settings, store_factory=store_factory, fetch=paged_fetch([]), complete=StubModel())
    return TestClient(app)


def test_index_serves_the_html_page():
    res = _client().get("/")
    assert res.status_code == 200
    assert "text/html" in res.headers["content-type"]
    assert "App Review Triage" in res.text


def test_digest_refuses_apps_outside_the_allowlist():
    res = _client().get("/api/digest", params={"app": "111111111", "country": "us"})
    assert res.status_code == 403


def test_digest_returns_null_when_nothing_has_been_saved_yet():
    res = _client().get("/api/digest", params={"app": "389801252", "country": "us"})
    assert res.status_code == 200
    assert res.json() == {"digest": None}


def test_run_without_a_token_is_refused():
    res = _client().post("/api/run", params={"app": "389801252", "country": "us"})
    assert res.status_code == 401


def test_run_with_a_wrong_token_is_refused():
    res = _client().post(
        "/api/run", params={"app": "389801252", "country": "us"}, headers={"Authorization": "Bearer nope"}
    )
    assert res.status_code == 401


def test_run_with_a_token_but_a_non_allowlisted_app_is_refused():
    res = _client().post(
        "/api/run", params={"app": "111111111", "country": "us"}, headers={"Authorization": "Bearer tok"}
    )
    assert res.status_code == 403


def test_run_is_refused_when_no_token_is_configured_even_with_a_header():
    res = _client(token=None).post(
        "/api/run", params={"app": "389801252", "country": "us"}, headers={"Authorization": "Bearer "}
    )
    assert res.status_code == 401


def test_unknown_routes_return_404():
    assert _client().get("/nope").status_code == 404


def test_unexpected_exception_becomes_a_generic_500_without_details():
    class Exploding(MemoryStore):
        async def latest_digest(self, app_id, country):
            raise RuntimeError("secret internal detail")

    client = TestClient(  # default client: if the error were re-raised, this test would fail
        create_app(Settings(apps=parse_apps("389801252:us"), run_token="tok"), Exploding, paged_fetch([]), StubModel()),
    )
    res = client.get("/api/digest", params={"app": "389801252", "country": "us"})
    assert res.status_code == 500
    assert res.json() == {"error": "internal error"}
    assert "secret" not in res.text


def test_settings_uses_default_batch_when_unset_and_parses_an_override():
    assert Settings.from_env({}).limits.classify_batch == 20
    assert Settings.from_env({"CLASSIFY_BATCH": "7"}).limits.classify_batch == 7


def test_settings_rejects_a_non_integer_batch_loudly():
    with pytest.raises(ValueError):
        Settings.from_env({"CLASSIFY_BATCH": "abc"})


def test_run_with_the_token_runs_the_pipeline_and_returns_its_summary():
    settings = Settings(apps=parse_apps("389801252:us"), run_token="tok", limits=replace(LIMITS, feed_delay_s=0.0))
    feed = [[review("1", "Crashes every time I open the camera.")]]
    client = TestClient(create_app(settings, MemoryStore, paged_fetch(feed), StubModel()))
    res = client.post("/api/run", params={"app": "389801252", "country": "us"}, headers={"Authorization": "Bearer tok"})
    assert res.status_code == 200
    body = res.json()
    assert body["fetched"] == 1 and body["newReviews"] == 1
    assert body["digest"]["skipped"].startswith("not enough actionable reviews")


def test_run_reports_a_feed_failure_as_bad_gateway_not_as_a_server_bug():
    res = _client().post(
        "/api/run", params={"app": "389801252", "country": "us"}, headers={"Authorization": "Bearer tok"}
    )
    assert res.status_code == 502
    assert res.json() == {"error": "review feed unavailable"}


def test_every_response_carries_the_security_headers():
    res = _client().get("/")
    assert res.headers["x-content-type-options"] == "nosniff"
    assert res.headers["x-frame-options"] == "DENY"
    assert res.headers["referrer-policy"] == "no-referrer"
    assert "default-src 'none'" in res.headers["content-security-policy"]


def test_the_digest_response_allows_a_short_shared_cache():
    res = _client().get("/api/digest", params={"app": "389801252", "country": "us"})
    assert res.headers["cache-control"] == "public, max-age=300"


@pytest.mark.parametrize("value", ["0", "51", "-3"])
def test_settings_rejects_a_batch_size_outside_one_to_fifty(value):
    with pytest.raises(ValueError, match="CLASSIFY_BATCH"):
        Settings.from_env({"CLASSIFY_BATCH": value})


def test_settings_accepts_the_batch_size_bounds():
    assert Settings.from_env({"CLASSIFY_BATCH": "1"}).limits.classify_batch == 1
    assert Settings.from_env({"CLASSIFY_BATCH": "50"}).limits.classify_batch == 50


def test_csp_hashes_match_the_inline_script_and_style_in_the_served_page():
    client = _client()
    html = client.get("/").text
    csp = client.get("/").headers["content-security-policy"]
    assert "unsafe-inline" not in csp
    for block in (html.split("<script>")[1].split("</script>")[0], html.split("<style>")[1].split("</style>")[0]):
        digest = base64.b64encode(hashlib.sha256(block.encode("utf-8")).digest()).decode("ascii")
        assert f"'sha256-{digest}'" in csp


def test_model_outage_during_a_run_answers_503_without_details():
    settings = Settings(
        apps=parse_apps("389801252:us"), run_token="tok", limits=replace(LIMITS, classify_interval_s=0.0)
    )
    feed = [
        [review("1", "Crashes every time I open the camera."), review("2", "Login loop."), review("3", "Dark mode?")]
    ]
    app = create_app(settings, MemoryStore, paged_fetch(feed), StubModel(transport_failures=1000))
    res = TestClient(app).post(
        "/api/run", params={"app": "389801252", "country": "us"}, headers={"Authorization": "Bearer tok"}
    )
    assert res.status_code == 503
    assert res.json() == {"error": "model unavailable"}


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


def test_a_model_configuration_error_answers_500_with_a_fixed_message():
    async def refused(messages, max_tokens):
        raise ModelConfigError("gemini returned HTTP 401; check GEMINI_API_KEY")

    settings = Settings(apps=parse_apps("389801252:us"), run_token="tok", limits=replace(LIMITS, feed_delay_s=0.0))
    feed = [
        [review("1", "Crashes every time I open the camera."), review("2", "Login loop."), review("3", "Dark mode?")]
    ]
    app = create_app(settings, MemoryStore, paged_fetch(feed), refused)
    res = TestClient(app).post(
        "/api/run", params={"app": "389801252", "country": "us"}, headers={"Authorization": "Bearer tok"}
    )
    assert res.status_code == 500
    assert res.json() == {"error": "model configuration error"}
