from review_triage.domain.digest import MAX_THEMES, build_digest_messages, parse_digest, verify_digest
from review_triage.domain.text import extract_json_object, normalize_text

REVIEWS = {
    "101": {"id": "101", "content": "I love the app but I just don\u2019t understand why my account is restricted."},
    "102": {"id": "102", "content": "Crashes every time I open the camera."},
    "103": {"id": "103", "content": "Please add dark mode."},
}


def theme(title, ids, quote_id, quote_text, category="bug"):
    return {
        "title": title,
        "category": category,
        "review_ids": ids,
        "quote": {"review_id": quote_id, "text": quote_text},
    }


def test_normalize_maps_curly_quotes_and_collapses_whitespace():
    assert normalize_text("don\u2019t   stop\n\u201cnow\u201d") == 'don\'t stop "now"'
    assert normalize_text(None) == ""


def test_extract_json_object_reports_missing_or_broken_json():
    assert not extract_json_object("no braces").ok
    assert not extract_json_object('{"a":').ok
    assert not extract_json_object(42).ok
    assert not extract_json_object('{"a" 1}').ok  # braces present, JSON broken
    assert extract_json_object('x {"a":1} y').value == {"a": 1}
    assert not extract_json_object("[1, 2]").ok


def test_keeps_verbatim_quote_despite_curly_vs_straight_apostrophe():
    out = verify_digest(
        {
            "themes": [
                theme("Account", ["101"], "101", "I just don't understand why my account is restricted", "complaint")
            ]
        },
        REVIEWS,
    )
    assert len(out["themes"]) == 1
    assert out["dropped"] == []


def test_drops_theme_citing_unknown_review_id():
    out = verify_digest({"themes": [theme("Ghost", ["999"], "999", "x")]}, REVIEWS)
    assert out["themes"] == []
    assert "unknown review_ids" in out["dropped"][0]["errors"][0]


def test_drops_paraphrased_quote():
    out = verify_digest({"themes": [theme("Camera", ["102"], "102", "The camera keeps crashing")]}, REVIEWS)
    assert out["themes"] == []
    assert any("not verbatim" in e for e in out["dropped"][0]["errors"])


def test_drops_quote_whose_review_is_not_in_review_ids():
    out = verify_digest({"themes": [theme("Mismatch", ["102"], "103", "Please add dark mode.")]}, REVIEWS)
    assert out["themes"] == []
    assert any("not in review_ids" in e for e in out["dropped"][0]["errors"])


def test_drops_empty_quote_and_missing_ids_together():
    out = verify_digest({"themes": [{"title": "Empty", "quote": {}}]}, REVIEWS)
    assert out["themes"] == []
    errors = out["dropped"][0]["errors"]
    assert "no review_ids" in errors
    assert "empty quote" in errors


def test_keeps_good_and_reports_bad_in_same_digest():
    out = verify_digest(
        {
            "themes": [
                theme("Good", ["103"], "103", "Please add dark mode.", "feature_request"),
                theme("Bad", ["404"], "404", "x"),
            ]
        },
        REVIEWS,
    )
    assert [t["title"] for t in out["themes"]] == ["Good"]
    assert [d["title"] for d in out["dropped"]] == ["Bad"]


def test_caps_number_of_themes():
    many = [theme(f"T{i}", ["102"], "102", "Crashes every time I open the camera.") for i in range(9)]
    assert len(verify_digest({"themes": many}, REVIEWS)["themes"]) == MAX_THEMES


def test_non_object_theme_is_dropped_not_crashing():
    out = verify_digest({"themes": ["just a string", None]}, REVIEWS)
    assert out["themes"] == []
    assert len(out["dropped"]) == 2
    assert out["dropped"][0]["title"] == ""


def test_theme_with_non_list_ids_and_non_object_quote_is_dropped():
    out = verify_digest({"themes": [{"title": "Odd", "review_ids": "102", "quote": "text"}]}, REVIEWS)
    assert out["themes"] == []
    assert "no review_ids" in out["dropped"][0]["errors"]


def test_missing_themes_key_yields_no_themes():
    assert verify_digest({}, REVIEWS) == {"themes": [], "dropped": []}


def test_parse_digest_requires_themes_array():
    assert not parse_digest('{"summary":"x"}').ok
    assert not parse_digest('{"themes":"nope"}').ok
    assert not parse_digest("no json").ok
    assert parse_digest('{"themes":[]}').ok


def test_drops_a_title_that_contains_a_link():
    out = verify_digest(
        {"themes": [theme("Visit http://evil.example", ["102"], "102", "Crashes every time I open the camera.")]},
        REVIEWS,
    )
    assert out["themes"] == []
    assert "title contains a link" in out["dropped"][0]["errors"]


def test_drops_an_empty_title():
    out = verify_digest({"themes": [theme("   ", ["102"], "102", "Crashes every time I open the camera.")]}, REVIEWS)
    assert "empty title" in out["dropped"][0]["errors"]


def test_drops_an_unknown_category():
    out = verify_digest(
        {"themes": [theme("Camera", ["102"], "102", "Crashes every time I open the camera.", "exploit")]}, REVIEWS
    )
    assert any("unknown category" in e for e in out["dropped"][0]["errors"])


def test_digest_prompt_treats_review_text_as_untrusted():
    msgs = build_digest_messages([{"id": "1", "rating": 1, "version": "2", "category": "bug", "content": "x"}])
    assert "untrusted" in msgs[0]["content"]


def test_digest_messages_truncate_each_review():
    msgs = build_digest_messages(
        [{"id": "1", "rating": 1, "version": "2", "category": "bug", "content": "z" * 1000}],
        content_chars=50,
    )
    assert "z" * 50 in msgs[1]["content"]
    assert "z" * 51 not in msgs[1]["content"]
