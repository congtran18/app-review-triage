"""Outbound HTTP for local runs and the smoke test. The Worker supplies its own fetch adapter in entry.py."""

import httpx

from review_triage.config import USER_AGENT


async def httpx_post(url: str, headers: dict[str, str], body: str) -> tuple[int, str]:
    async with httpx.AsyncClient(timeout=30.0, headers={"User-Agent": USER_AGENT}) as client:
        response = await client.post(url, headers=headers, content=body)
        return response.status_code, response.text


async def httpx_fetch(url: str) -> tuple[int, str]:
    async with httpx.AsyncClient(
        timeout=10.0,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    ) as client:
        response = await client.get(url)
        return response.status_code, response.text
