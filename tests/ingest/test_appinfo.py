import pytest
from helpers import run

from review_triage.ingest.appinfo import build_lookup_url, fetch_app_info

GOOD = (
    '{"resultCount":1,"results":[{"trackName":"Instagram","sellerName":"Instagram, Inc.",'
    '"averageUserRating":4.69,"userRatingCount":29793721}]}'
)


def _fetch(status, body):
    async def fetch(_url):
        return status, body

    return fetch


def test_the_lookup_url_names_the_app_and_country():
    assert build_lookup_url("389801252", "us") == "https://itunes.apple.com/lookup?id=389801252&country=us"


def test_a_good_answer_gives_the_name_seller_rating_and_count():
    info = run(fetch_app_info("389801252", "us", _fetch(200, GOOD)))
    assert info == {"name": "Instagram", "seller": "Instagram, Inc.", "rating": 4.69, "ratingCount": 29793721}


def test_a_non_200_answer_gives_none_and_does_not_raise():
    assert run(fetch_app_info("389801252", "us", _fetch(503, ""))) is None


def test_bad_json_gives_none_and_does_not_raise():
    assert run(fetch_app_info("389801252", "us", _fetch(200, "<html>"))) is None


def test_an_empty_result_list_gives_none():
    assert run(fetch_app_info("1", "us", _fetch(200, '{"results":[]}'))) is None


def test_a_result_that_is_not_an_object_gives_none():
    assert run(fetch_app_info("1", "us", _fetch(200, '{"results":["oops"]}'))) is None


def test_a_result_without_a_name_gives_none():
    assert run(fetch_app_info("1", "us", _fetch(200, '{"results":[{"trackName":"  "}]}'))) is None


def test_a_transport_error_gives_none_and_does_not_raise():
    async def broken(_url):
        raise OSError("connection reset")

    assert run(fetch_app_info("1", "us", broken)) is None


@pytest.mark.parametrize("seller", [None, ""])
def test_a_missing_seller_is_stored_as_none(seller):
    body = '{"results":[{"trackName":"App","sellerName":%s}]}' % ("null" if seller is None else '""')
    info = run(fetch_app_info("1", "us", _fetch(200, body)))
    assert info["seller"] is None
