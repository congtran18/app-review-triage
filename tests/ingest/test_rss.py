import pytest
from helpers import feed_page_json, load_feed_fixture, paged_fetch, review, run

from review_triage.ingest import rss
from review_triage.ingest.rss import (
    MAX_PAGES,
    FeedError,
    Pacing,
    build_feed_url,
    fetch_all_reviews,
    parse_reviews,
    to_utc_iso,
)

APP = "389801252"
NO_DELAY = Pacing(delay_s=0)


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch):
    # Retries back off for real seconds in production. Tests skip the wait.
    monkeypatch.setattr(rss, "RETRY_BACKOFF_S", 0)


def test_build_feed_url_has_the_documented_shape():
    assert build_feed_url(APP, "us", 2) == (
        "https://itunes.apple.com/us/rss/customerreviews/page=2/id=389801252/sortby=mostrecent/json"
    )


@pytest.mark.parametrize(
    "app_id, country, page",
    [
        ("389801252/../x", "us", 1),
        (APP, "usa", 1),
        (APP, "us\n", 1),  # a trailing newline must not pass the country check
        (APP, "us", 0),
        (APP, "us", MAX_PAGES + 1),
        ("1234", "us", 1),
    ],
)
def test_build_feed_url_rejects_unsafe_input(app_id, country, page):
    with pytest.raises(ValueError):
        build_feed_url(app_id, country, page)


def test_to_utc_iso_converts_offsets_so_string_order_matches_time_order():
    assert to_utc_iso("2026-12-06T22:04:00-07:00") == "2026-12-07T05:04:00Z"
    assert to_utc_iso("not a date") is None
    assert to_utc_iso("2026-12-06T22:04:00") is None  # no timezone: refuse to guess
    assert to_utc_iso(None) is None


def test_parse_reviews_keeps_every_review_on_a_real_page():
    reviews = parse_reviews(load_feed_fixture(), APP)
    assert len(reviews) == 4
    assert all(1 <= r["rating"] <= 5 for r in reviews)


def test_parse_reviews_maps_real_fields_and_utc_timestamp():
    feed = load_feed_fixture()
    first = parse_reviews(feed, APP)[0]
    assert first["id"] == "14882103170"
    assert first["rating"] == 5
    assert first["version"] == "457.1"
    assert first["author"] == "Lol Awesome Jaime"
    expected = to_utc_iso(feed["feed"]["entry"][0]["updated"]["label"])
    assert first["updatedAt"] == expected and first["updatedAt"].endswith("Z")


def test_parse_reviews_keeps_original_curly_apostrophe():
    second = next(r for r in parse_reviews(load_feed_fixture(), APP) if r["id"] == "14882080115")
    assert second["title"] == "instants"
    assert "don\u2019t understand" in second["content"]


def test_parse_reviews_drops_malformed_rows():
    bad = {
        "feed": {
            "entry": [
                {"im:rating": {"label": "9"}, "id": {"label": "1"}},
                {"im:rating": {"label": "3"}, "content": {"label": "no id"}},
                {"im:rating": {"label": "many"}, "id": {"label": "7"}},
                {"im:rating": {"label": "2"}, "id": {"label": "42"}, "content": {"label": "ok"}},
                "a bare string instead of an object",
            ]
        }
    }
    assert [r["id"] for r in parse_reviews(bad, APP)] == ["42"]


def test_parse_reviews_tolerates_missing_optional_fields_and_bad_vote_counts():
    feed = {
        "feed": {
            "entry": [
                {
                    "im:rating": {"label": "4"},
                    "id": {"label": "5"},
                    "author": "plain string, not an object",
                    "im:voteCount": {"label": "lots"},
                }
            ]
        }
    }
    (row,) = parse_reviews(feed, APP)
    assert row["author"] is None
    assert row["votes"] == 0
    assert row["version"] is None and row["title"] == "" and row["content"] == ""
    assert row["updatedAt"] is None


@pytest.mark.parametrize("feed", [{"feed": "not an object"}, {"feed": {}}, {}])
def test_parse_reviews_returns_nothing_for_a_page_without_entries(feed):
    assert parse_reviews(feed, APP) == []


def test_fetch_pages_until_http_400_and_dedupes():
    pages = [[review("a", "x"), review("b", "x")], [review("b", "x"), review("c", "x")]]
    visits: list[int] = []
    out = run(fetch_all_reviews(APP, "us", paged_fetch(pages, visits), pacing=NO_DELAY))
    assert sorted(r["id"] for r in out) == ["a", "b", "c"]
    assert visits == [1, 2, 3]  # page 3 answers 400 and ends the feed


def test_fetch_stops_early_when_on_page_says_page_is_known():
    pages = [[review("a", "x")], [review("b", "x")], [review("c", "x")]]
    visits: list[int] = []

    async def already_known(_page):
        return True

    out = run(fetch_all_reviews(APP, "us", paged_fetch(pages, visits), pacing=NO_DELAY, on_page=already_known))
    assert len(out) == 1
    assert visits == [1], "page 2 must not be requested once page 1 is known"


def test_fetch_treats_http_400_on_page_one_as_an_error_not_an_empty_feed():
    with pytest.raises(FeedError, match="page 1 returned HTTP 400"):
        run(fetch_all_reviews(APP, "us", paged_fetch([]), pacing=NO_DELAY))


def test_fetch_ends_quietly_on_http_404_after_page_one():
    page_one = feed_page_json([review("a", "x")])

    async def fetch(url):
        return (200, page_one) if "page=1/" in url else (404, "")

    assert [r["id"] for r in run(fetch_all_reviews(APP, "us", fetch, pacing=NO_DELAY))] == ["a"]


def test_fetch_reports_an_error_for_a_later_page_that_fails():
    page_one = feed_page_json([review("a", "x")])

    async def fetch(url):
        return (200, page_one) if "page=1/" in url else (500, "")

    with pytest.raises(FeedError, match="RSS page 2 returned HTTP 500"):
        run(fetch_all_reviews(APP, "us", fetch, pacing=NO_DELAY))


def test_fetch_stops_on_an_empty_page_after_the_first():
    page_one = feed_page_json([review("a", "x")])

    async def fetch(url):
        return (200, page_one) if "page=1/" in url else (200, '{"feed":{"entry":[]}}')

    assert [r["id"] for r in run(fetch_all_reviews(APP, "us", fetch, pacing=NO_DELAY))] == ["a"]


def test_fetch_fails_when_the_first_page_is_empty_even_with_http_200():
    # Apple answers 200 with no entries for some requests. A watched app always has reviews, so this is a failure.
    async def fetch(_url):
        return 200, '{"feed":{"entry":[]}}'

    with pytest.raises(FeedError, match="RSS page 1 has no reviews"):
        run(fetch_all_reviews(APP, "us", fetch, pacing=NO_DELAY))


def test_fetch_retries_a_transport_error_then_succeeds():
    attempts: list[str] = []
    page_one = feed_page_json([review("a", "x")])

    async def flaky(url):
        attempts.append(url)
        if len(attempts) == 1:
            raise ConnectionError("connection reset")
        return (200, page_one) if "page=1/" in url else (400, "")

    assert [r["id"] for r in run(fetch_all_reviews(APP, "us", flaky, pacing=NO_DELAY))] == ["a"]
    assert len(attempts) == 3  # failed page 1, successful page 1, page 2 answers 400


def test_fetch_gives_up_after_the_last_attempt_on_a_transport_error():
    attempts: list[str] = []

    async def down(url):
        attempts.append(url)
        raise ConnectionError("network unreachable")

    with pytest.raises(ConnectionError):
        run(fetch_all_reviews(APP, "us", down, pacing=NO_DELAY))
    assert len(attempts) == 3


def test_fetch_raises_on_persistent_5xx():
    async def down(_url):
        return 503, ""

    with pytest.raises(FeedError, match="HTTP 503"):
        run(fetch_all_reviews(APP, "us", down, pacing=NO_DELAY))


def test_fetch_reports_non_json_body_clearly():
    async def html(_url):
        return 200, "<html>blocked</html>"

    with pytest.raises(FeedError, match="not valid JSON"):
        run(fetch_all_reviews(APP, "us", html, pacing=NO_DELAY))


def test_fetch_treats_a_json_array_body_on_page_one_as_an_empty_first_page():
    async def array(_url):
        return 200, "[1, 2]"

    with pytest.raises(FeedError, match="RSS page 1 has no reviews"):
        run(fetch_all_reviews(APP, "us", array, pacing=NO_DELAY))


def test_fetch_waits_between_pages_when_a_delay_is_set():
    pages = [[review("a", "x")], [review("b", "x")]]
    visits: list[int] = []
    out = run(fetch_all_reviews(APP, "us", paged_fetch(pages, visits), pacing=Pacing(max_pages=2, delay_s=0.01)))
    assert sorted(r["id"] for r in out) == ["a", "b"]
    assert visits == [1, 2]


def test_fetch_never_requests_more_than_max_pages():
    pages = [[review(f"r{p}", "x")] for p in range(1, 16)]
    visits: list[int] = []
    run(fetch_all_reviews(APP, "us", paged_fetch(pages, visits), pacing=Pacing(max_pages=50, delay_s=0)))
    assert len(visits) == MAX_PAGES
