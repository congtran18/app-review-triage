import json

import pytest
from helpers import run

from review_triage.infra.llm import GEMINI_URL, ModelConfigError, gemini_complete

MESSAGES = [{"role": "user", "content": "hi"}]
SYSTEM_AND_USER = [{"role": "system", "content": "S"}, {"role": "user", "content": "U"}]
OK_BODY = json.dumps({"steps": [{"type": "model_output", "content": [{"type": "text", "text": "ok"}]}]})


class FakePost:
    """Returns the given (status, text) pairs in order and records every call."""

    def __init__(self, *responses: tuple[int, str]) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[str, dict[str, str], str]] = []

    async def __call__(self, url: str, headers: dict[str, str], body: str) -> tuple[int, str]:
        self.calls.append((url, headers, body))
        return self.responses.pop(0)


class Sleeps:
    def __init__(self) -> None:
        self.delays: list[float] = []

    async def __call__(self, delay: float) -> None:
        self.delays.append(delay)


def test_gemini_sends_key_model_system_input_and_store_false():
    post = FakePost((200, OK_BODY))
    assert run(gemini_complete("KEY", "gemini-x", post)(SYSTEM_AND_USER, 64)) == "ok"
    url, headers, body = post.calls[0]
    assert url == GEMINI_URL and headers["x-goog-api-key"] == "KEY"
    assert json.loads(body) == {
        "model": "gemini-x",
        "input": "U",
        "system_instruction": "S",
        "store": False,
        "generation_config": {"max_output_tokens": 64},
    }


def test_gemini_joins_the_text_of_model_output_steps_and_ignores_other_steps():
    payload = {
        "steps": [
            {"type": "thought", "content": [{"type": "text", "text": "private reasoning"}]},
            {"type": "model_output", "content": [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]},
            {"type": "function_call", "content": [{"type": "text", "text": "not the answer"}]},
        ]
    }
    post = FakePost((200, json.dumps(payload)))
    assert run(gemini_complete("k", "m", post)(SYSTEM_AND_USER, 1)) == "ab"


def test_gemini_retries_a_429_once_then_succeeds():
    post = FakePost((429, ""), (200, OK_BODY))
    sleeps = Sleeps()
    assert run(gemini_complete("k", "m", post, sleep=sleeps)(SYSTEM_AND_USER, 1)) == "ok"
    assert len(post.calls) == 2 and sleeps.delays == [2.0]


def test_gemini_gives_up_after_three_retries_and_the_error_stays_retryable():
    post = FakePost((503, ""), (503, ""), (503, ""), (503, ""))
    sleeps = Sleeps()
    with pytest.raises(RuntimeError, match="after retries") as info:
        run(gemini_complete("k", "m", post, sleep=sleeps)(SYSTEM_AND_USER, 1))
    assert not isinstance(info.value, ModelConfigError)
    assert len(post.calls) == 4 and sleeps.delays == [2.0, 4.0, 8.0]


def test_gemini_bad_key_is_a_configuration_error_with_no_retry_and_no_echo():
    marker = "fake-key-value"
    post = FakePost((401, f"invalid key {marker}"))
    sleeps = Sleeps()
    with pytest.raises(ModelConfigError, match="HTTP 401") as info:
        run(gemini_complete(marker, "m", post, sleep=sleeps)(SYSTEM_AND_USER, 1))
    assert len(post.calls) == 1 and sleeps.delays == []
    assert marker not in str(info.value) and "invalid key" not in str(info.value)


@pytest.mark.parametrize(
    "text",
    ['{"steps": []}', '{"steps": [{"content": [{"text": "  "}]}]}', "{}"],
)
def test_gemini_without_text_raises_so_the_review_stays_pending(text):
    with pytest.raises(RuntimeError, match="no text"):
        run(gemini_complete("k", "m", FakePost((200, text)))(SYSTEM_AND_USER, 1))
