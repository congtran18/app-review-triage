"""The Post transport for the Workers runtime, built on the JavaScript fetch() global (ADR-18).

Only the Worker imports this. `js` and `pyodide` exist in the Workers runtime, not in the local test environment, so
the imports sit inside the function and the module loads anywhere."""

from typing import Any


async def workers_post(url: str, headers: dict[str, str], body: str) -> tuple[int, str]:
    # Workers-only modules, deliberately imported here rather than at module top (see docstring).
    from js import Object, fetch  # noqa: PLC0415
    from pyodide.ffi import to_js  # noqa: PLC0415

    options: Any = to_js(
        {"method": "POST", "headers": headers, "body": body},
        dict_converter=Object.fromEntries,
    )
    response = await fetch(url, options)
    return int(response.status), str(await response.text())
