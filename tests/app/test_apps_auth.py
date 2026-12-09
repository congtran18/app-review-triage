import pytest

from review_triage.app.apps import AppRef, is_allowed, parse_apps
from review_triage.app.auth import is_authorized


def test_parse_apps_reads_pairs_and_defaults_country_to_us():
    assert parse_apps("389801252:us, 123456789:gb,987654321") == [
        AppRef("389801252", "us"),
        AppRef("123456789", "gb"),
        AppRef("987654321", "us"),
    ]


def test_parse_apps_rejects_a_malformed_entry_instead_of_dropping_it():
    with pytest.raises(ValueError, match="abc:us"):
        parse_apps("abc:us,389801252:us")
    with pytest.raises(ValueError, match="USA"):
        parse_apps("389801252:USA")


def test_parse_apps_ignores_empty_parts_and_handles_no_config():
    assert parse_apps("389801252:us,") == [AppRef("389801252", "us")]
    assert parse_apps(None) == []


def test_is_allowed_matches_app_and_country():
    apps = parse_apps("389801252:us")
    assert is_allowed(apps, "389801252", "us")
    assert not is_allowed(apps, "389801252", "gb")
    assert not is_allowed(apps, "111111111", "us")


def test_is_authorized_needs_the_exact_bearer_token():
    assert is_authorized("Bearer s3cret", "s3cret")
    assert not is_authorized("Bearer wrong", "s3cret")
    assert not is_authorized(None, "s3cret")


def test_is_authorized_refuses_when_no_token_is_configured():
    assert not is_authorized("Bearer ", None)
    assert not is_authorized("Bearer ", "")
