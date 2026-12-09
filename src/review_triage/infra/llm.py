"""Model adapters. complete(messages, max_tokens) -> str. The pipeline decides what a failure means.

Two providers are registered in entry.py:
- gemini (the default): the Gemini Interactions endpoint, with the key held as a Worker secret.
- workers_ai: the Workers AI binding, which needs no key.

Failure contract:
- Retryable (429, 5xx, empty text, transport errors): the error is raised and the review stays pending.
  Gemini retries 429 and 5xx three times with backoff before raising (ADR-13).
- Configuration (other 4xx, such as a bad key or an unknown model): ModelConfigError. The run stops, because a
  retry cannot fix it.

UNVERIFIED on the live platform for the Workers AI path: the call shape follows the documented JavaScript binding.
The Gemini response shape was checked live on 2026-12-09 with gemini-3.5-flash-lite."""

import asyncio
import json
from collections.abc import Awaitable, Callable
from typing import Any

Complete = Callable[[list[dict[str, str]], int], Awaitable[str]]
# (url, headers, json_body) -> (status, text). Injected so the Worker and local runs use different transports.
Post = Callable[[str, dict[str, str], str], Awaitable[tuple[int, str]]]
Sleep = Callable[[float], Awaitable[None]]

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
# Sent by the Google docs examples as read on 2026-12-09.
GEMINI_API_REVISION = "2026-05-20"
GEMINI_RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
# One delay per retry, so the first attempt plus three retries is the whole budget (about 14 s of waiting).
# A 503 under load often clears within seconds, and the first two-retry budget was too short (ADR-13).
GEMINI_BACKOFF_S = (2.0, 4.0, 8.0)


class ModelConfigError(RuntimeError):
    """The provider refused the request for a reason a retry cannot fix, such as a bad key or an unknown model."""


def workers_ai_complete(ai_binding: Any, model: str) -> Complete:
    async def complete(messages: list[dict[str, str]], max_tokens: int) -> str:
        out = await ai_binding.run(model, {"messages": messages, "max_tokens": max_tokens, "temperature": 0})
        response = out.get("response") if isinstance(out, dict) else getattr(out, "response", None)
        if not isinstance(response, str) or not response.strip():
            # Raised, not returned: an empty reply is a transient failure. Returning "" would mark the review
            # as unparseable, and it would never be retried.
            raise RuntimeError("model returned no text")
        return response

    return complete


def gemini_complete(api_key: str, model: str, post: Post, sleep: Sleep = asyncio.sleep) -> Complete:
    async def complete(messages: list[dict[str, str]], max_tokens: int) -> str:
        system = "\n".join(m["content"] for m in messages if m["role"] == "system")
        user = "\n".join(m["content"] for m in messages if m["role"] != "system")
        body = {
            "model": model,
            "input": user,
            "system_instruction": system,
            "store": False,  # stateless: each review is classified on its own
            "generation_config": {"max_output_tokens": max_tokens},
        }
        headers = {
            "x-goog-api-key": api_key,
            "Content-Type": "application/json",
            "Api-Revision": GEMINI_API_REVISION,
        }
        status, text = await _post_with_retry(post, sleep, GEMINI_URL, headers, json.dumps(body))
        if status in GEMINI_RETRY_STATUSES:
            raise RuntimeError(f"gemini returned HTTP {status} after retries")
        if status != 200:
            # The status is enough for the log. The body can echo request data, so it is kept out of the error.
            raise ModelConfigError(f"gemini returned HTTP {status}; check GEMINI_API_KEY and GEMINI_MODEL")
        reply = _interaction_text(json.loads(text))
        if not reply.strip():
            raise RuntimeError("model returned no text")
        return reply

    return complete


async def _post_with_retry(post: Post, sleep: Sleep, url: str, headers: dict[str, str], body: str) -> tuple[int, str]:
    status, text = await post(url, headers, body)
    for delay in GEMINI_BACKOFF_S:
        if status not in GEMINI_RETRY_STATUSES:
            break
        await sleep(delay)
        status, text = await post(url, headers, body)
    return status, text


def _interaction_text(payload: dict[str, Any]) -> str:
    steps = payload.get("steps") or []
    last = steps[-1] if steps else {}
    blocks = last.get("content") or []
    return "".join(block.get("text") or "" for block in blocks)
