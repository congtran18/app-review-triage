import pytest
from helpers import run

from review_triage.dispatch import (
    CRON_TO_WORKFLOW,
    DispatchError,
    build_dispatch,
    dispatch,
    dispatch_for_cron,
    workflow_for_cron,
)

TOKEN = "github_pat_TESTONLY_1234567890"  # noqa: S105 - fake token, asserted never to leak into errors


class Post:
    """Answers each call with the next (status, body) or raises the next exception."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls: list[tuple[str, dict[str, str], str]] = []

    async def __call__(self, url, headers, body):
        self.calls.append((url, headers, body))
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer


async def no_wait(_seconds):
    return None


def test_each_cron_maps_to_its_workflow():
    assert workflow_for_cron("23 */6 * * *") == "ingest.yml"
    assert workflow_for_cron("41 */6 * * *") == "watchdog.yml"
    assert workflow_for_cron("0 3 * * *") is None


def test_the_request_targets_the_workflow_dispatch_endpoint_on_main():
    url, headers, body = build_dispatch("ingest.yml", TOKEN)
    assert url == ("https://api.github.com/repos/congtran18/app-review-triage/actions/workflows/ingest.yml/dispatches")
    assert headers["Authorization"] == f"Bearer {TOKEN}"
    assert headers["X-GitHub-Api-Version"] == "2022-11-28"
    assert headers["User-Agent"]
    assert body == '{"ref": "main"}'


def test_a_204_answer_means_the_run_is_queued():
    post = Post((204, ""))
    run(dispatch("ingest.yml", TOKEN, post, no_wait))
    assert len(post.calls) == 1


def test_a_refused_token_is_not_retried_and_the_token_never_appears_in_the_error():
    post = Post((401, '{"message":"Bad credentials"}'))
    with pytest.raises(DispatchError, match="HTTP 401") as info:
        run(dispatch("ingest.yml", TOKEN, post, no_wait))
    assert len(post.calls) == 1
    assert TOKEN not in str(info.value)


def test_a_rate_limit_is_retried_until_it_succeeds():
    post = Post((429, ""), (503, ""), (204, ""))
    run(dispatch("watchdog.yml", TOKEN, post, no_wait))
    assert len(post.calls) == 3


def test_a_transport_error_is_retried_then_succeeds():
    post = Post(OSError("reset"), (204, ""))
    run(dispatch("ingest.yml", TOKEN, post, no_wait))
    assert len(post.calls) == 2


def test_persistent_server_errors_give_up_after_the_budget():
    post = Post((500, ""), (502, ""), (503, ""), (504, ""))
    with pytest.raises(DispatchError, match="HTTP 503"):
        run(dispatch("ingest.yml", TOKEN, post, no_wait))
    assert len(post.calls) == 3  # first try plus two retries, as BACKOFF_S defines


def test_persistent_transport_errors_give_up_without_the_token():
    post = Post(OSError("a"), OSError("b"), OSError("c"))
    with pytest.raises(DispatchError, match="could not reach GitHub: OSError") as info:
        run(dispatch("ingest.yml", TOKEN, post, no_wait))
    assert TOKEN not in str(info.value)


def test_a_known_cron_with_a_token_dispatches_its_workflow():
    post = Post((204, ""))
    result = run(dispatch_for_cron("41 */6 * * *", TOKEN, post, no_wait))
    assert result == {"cron": "41 */6 * * *", "action": "dispatched", "workflow": "watchdog.yml"}
    assert post.calls[0][0].endswith("/watchdog.yml/dispatches")


def test_an_unknown_cron_does_nothing_and_says_so():
    post = Post()
    result = run(dispatch_for_cron("0 3 * * *", TOKEN, post, no_wait))
    assert result["action"].startswith("ignored")
    assert post.calls == []


def test_a_missing_token_fails_loudly_instead_of_skipping_the_run():
    post = Post()
    with pytest.raises(DispatchError, match="GITHUB_DISPATCH_TOKEN is not set"):
        run(dispatch_for_cron("23 */6 * * *", None, post, no_wait))
    assert post.calls == []


def test_the_map_has_exactly_the_two_scheduled_workflows():
    assert sorted(CRON_TO_WORKFLOW.values()) == ["ingest.yml", "watchdog.yml"]
