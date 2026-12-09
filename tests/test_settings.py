"""Settings from the environment. APPS is the allowlist both the Worker and the scheduled jobs read. CLASSIFY_BATCH is
read by the ingest job only."""

import pytest

from review_triage.app.apps import AppRef
from review_triage.settings import Settings


def test_apps_come_from_the_apps_variable():
    assert Settings.from_env({"APPS": "389801252:us"}).apps == [AppRef("389801252", "us")]


def test_batch_defaults_when_unset_and_parses_an_override():
    assert Settings.from_env({}).limits.classify_batch == 20
    assert Settings.from_env({"CLASSIFY_BATCH": "7"}).limits.classify_batch == 7


def test_a_non_integer_batch_fails_loudly():
    with pytest.raises(ValueError):
        Settings.from_env({"CLASSIFY_BATCH": "abc"})


@pytest.mark.parametrize("value", ["0", "51", "-3"])
def test_a_batch_size_outside_one_to_fifty_is_rejected(value):
    with pytest.raises(ValueError, match="CLASSIFY_BATCH"):
        Settings.from_env({"CLASSIFY_BATCH": value})


def test_the_batch_size_bounds_are_accepted():
    assert Settings.from_env({"CLASSIFY_BATCH": "1"}).limits.classify_batch == 1
    assert Settings.from_env({"CLASSIFY_BATCH": "50"}).limits.classify_batch == 50
