import sys
import types

import pytest
from helpers import run

from review_triage.infra.workers_http import workers_post


@pytest.fixture
def runtime(monkeypatch: pytest.MonkeyPatch) -> dict:
    """Stands in for the Workers runtime modules `js` and `pyodide.ffi`, and records what the adapter sends."""
    seen: dict = {"calls": []}

    class Response:
        status = 204

        async def text(self) -> str:
            return ""

    async def fetch(url, options):
        seen["calls"].append((url, options))
        return Response()

    js = types.ModuleType("js")
    js.fetch = fetch
    js.Object = types.SimpleNamespace(fromEntries=dict)  # the converter is passed through, not called here
    ffi = types.ModuleType("pyodide.ffi")
    ffi.to_js = lambda value, dict_converter=None: value
    pyodide = types.ModuleType("pyodide")
    pyodide.ffi = ffi
    monkeypatch.setitem(sys.modules, "js", js)
    monkeypatch.setitem(sys.modules, "pyodide", pyodide)
    monkeypatch.setitem(sys.modules, "pyodide.ffi", ffi)
    return seen


def test_the_adapter_sends_a_post_with_headers_and_body_and_returns_status_and_text(runtime):
    status, text = run(workers_post("https://api.github.com/x", {"Authorization": "Bearer t"}, '{"ref": "main"}'))
    assert (status, text) == (204, "")
    url, options = runtime["calls"][0]
    assert url == "https://api.github.com/x"
    assert options == {"method": "POST", "headers": {"Authorization": "Bearer t"}, "body": '{"ref": "main"}'}
