from review_triage.domain.classify import CATEGORIES, build_classify_messages, parse_classification


def test_accepts_clean_json():
    r = parse_classification('{"category":"bug","severity":3,"reason":"app crashes on launch"}')
    assert r.ok
    assert r.value == {"category": "bug", "severity": 3, "reason": "app crashes on launch"}


def test_extracts_json_wrapped_in_prose():
    r = parse_classification('Here you go: {"category":"praise","severity":1,"reason":"nice"} Done.')
    assert r.ok and r.value["category"] == "praise"


def test_rejects_unknown_category():
    r = parse_classification('{"category":"rant","severity":1,"reason":"x"}')
    assert not r.ok and "bad category" in r.error


def test_rejects_severity_out_of_range_or_wrong_type():
    assert not parse_classification('{"category":"bug","severity":7,"reason":"x"}').ok
    assert not parse_classification('{"category":"bug","severity":"3","reason":"x"}').ok
    # bool is an int subclass in Python: True must not pass as severity 1
    assert not parse_classification('{"category":"bug","severity":true,"reason":"x"}').ok


def test_rejects_no_json_broken_json_and_non_string():
    assert not parse_classification("I think it is a bug.").ok
    assert not parse_classification('{"category":"bug",').ok
    assert not parse_classification(None).ok
    assert not parse_classification("[1, 2]").ok


def test_truncates_long_reasons():
    r = parse_classification('{"category":"other","severity":1,"reason":"%s"}' % ("x" * 500))
    assert len(r.value["reason"]) == 120


def test_prompt_lists_every_category_and_forbids_guessing():
    msgs = build_classify_messages({"rating": 1, "title": "Broken", "content": "It never loads."})
    for c in CATEGORIES:
        assert c in msgs[0]["content"]
    assert "Do not guess" in msgs[0]["content"]
    assert "Rating: 1/5" in msgs[1]["content"]


def test_classify_prompt_treats_review_text_as_untrusted():
    msgs = build_classify_messages({"rating": 1, "title": "", "content": "x"})
    assert "untrusted" in msgs[0]["content"]


def test_prompt_truncates_long_content():
    msgs = build_classify_messages({"rating": 2, "title": "", "content": "a" * 5000}, content_chars=100)
    assert len(msgs[1]["content"]) < 200
