import httpx
from helpers import run

from review_triage.infra.http import USER_AGENT, httpx_fetch, httpx_post


def test_httpx_fetch_sends_the_user_agent_and_returns_status_and_text(monkeypatch):
    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["user_agent"] = request.headers["user-agent"]
        seen["url"] = str(request.url)
        return httpx.Response(200, text="body")

    real_client = httpx.AsyncClient

    def client_with_mock_transport(**kwargs):
        return real_client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", client_with_mock_transport)
    assert run(httpx_fetch("https://example.test/feed")) == (200, "body")
    assert seen == {"user_agent": USER_AGENT, "url": "https://example.test/feed"}


def test_httpx_fetch_returns_error_statuses_without_raising(monkeypatch):
    real_client = httpx.AsyncClient

    def client_with_mock_transport(**kwargs):
        return real_client(transport=httpx.MockTransport(lambda _r: httpx.Response(503, text="busy")), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", client_with_mock_transport)
    assert run(httpx_fetch("https://example.test/feed")) == (503, "busy")


def test_httpx_post_sends_headers_and_the_body(monkeypatch):
    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["key"] = request.headers["x-goog-api-key"]
        seen["body"] = request.content.decode()
        return httpx.Response(200, text="ok")

    real_client = httpx.AsyncClient

    def client_with_mock_transport(**kwargs):
        return real_client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", client_with_mock_transport)
    assert run(httpx_post("https://example.test/x", {"x-goog-api-key": "k"}, '{"a":1}')) == (200, "ok")
    assert seen == {"key": "k", "body": '{"a":1}'}
