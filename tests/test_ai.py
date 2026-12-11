"""Validators, copy guard and deterministic fallbacks of the AI layer. No network."""
from __future__ import annotations

import json
import os
import time

import pytest

from pipeline import ai, digest, summarize
from pipeline.common import write_story

DESC = ("OpenAI on Tuesday released GPT-5.2, a new version of its flagship model that it says "
        "cuts hallucinations by 40% and supports a 400,000-token context window. The model is "
        "available to ChatGPT Plus subscribers today and to developers through the API at $2 per "
        "million input tokens.")


def make_story(**kw) -> dict:
    s = {
        "id": "abc123def456", "slug": "openai-releases-gpt-5-2", "title": "OpenAI releases GPT-5.2 - The Verge",
        "date": "2026-12-09T15:00:00Z", "category": "models", "tags": ["openai"], "summary": None,
        "key_points": None, "why_it_matters": None,
        "sources": [{"url": "https://www.theverge.com/ai/openai-gpt-5-2", "publisher": "The Verge",
                     "title": "OpenAI releases GPT-5.2 with fewer hallucinations"}],
        "image": None, "signals": {"description": DESC}, "importance": 70, "origin": "rss", "ai": None,
        "updated": "2026-12-09T15:00:00Z",
    }
    s.update(kw)
    return s


GOOD = {
    "id": "abc123def456",
    "title": "OpenAI releases GPT-5.2 with a 400,000-token context window",
    "summary": ("OpenAI has shipped GPT-5.2, an update to its main model, according to The Verge. "
                "The company claims the release lowers the rate of made-up answers by 40% and can read "
                "up to 400,000 tokens at once. ChatGPT Plus users get access first, while developers pay "
                "$2 per million input tokens through the API."),
    "key_points": ["GPT-5.2 reaches ChatGPT Plus subscribers first",
                   "OpenAI claims 40% fewer hallucinations",
                   "API pricing starts at $2 per million input tokens"],
    "why_it_matters": "Cheaper, longer-context models change what developers can build on top of ChatGPT.",
    "category": "models",
    "tags": ["OpenAI", "gpt-5.2", "AI", "#chatgpt"],
    "outlook": {"side": "good", "score": 20, "why": "A cheaper, more accurate model widens access for developers."},
}


# ---------------------------------------------------------------- copy guard


def test_copy_guard_finds_nine_word_run():
    src = "The quick brown fox jumps over the lazy dog near the river bank today"
    assert ai.copied_run("Reports say the quick brown fox jumps over the lazy dog near it", [src]) \
        == "the quick brown fox jumps over the lazy dog"


def test_copy_guard_allows_eight_words():
    src = "The quick brown fox jumps over the lazy dog near the river"
    assert ai.copied_run("Then the quick brown fox jumps over the lazy cat", [src]) is None


def test_copy_guard_ignores_case_and_punctuation():
    src = "OpenAI, on Tuesday, released GPT-5.2: a new version of its flagship model!"
    cand = "openai on tuesday released gpt 5 2 a new version of its model"
    assert ai.copied_run(cand, [src]) is not None


def test_summary_copying_description_is_rejected():
    s = make_story()
    item = dict(GOOD, summary=("OpenAI on Tuesday released GPT-5.2, a new version of its flagship model "
                               "that it says cuts hallucinations by 40%. Developers can use it through "
                               "the API at $2 per million input tokens, according to The Verge report."))
    fields, reasons, _ = summarize.validate(s, item)
    assert fields is None
    assert any("copies the source phrase" in r for r in reasons)


# ---------------------------------------------------------------- validators


def test_good_entry_passes_and_is_cleaned():
    fields, reasons, notes = summarize.validate(make_story(), GOOD)
    assert reasons == [], reasons
    assert fields["title"] == GOOD["title"]
    assert fields["category"] == "models"
    assert fields["tags"] == ["openai", "gpt-5.2", "chatgpt"]  # lowercased, "ai" dropped, '#' stripped
    assert len(fields["key_points"]) == 3


def test_invented_number_is_rejected():
    item = dict(GOOD, summary=GOOD["summary"].replace("by 40%", "by 55%"))
    fields, reasons, _ = summarize.validate(make_story(), item)
    assert fields is None and any("numbers not in the input" in r for r in reasons)


def test_scaled_numbers_match():
    allowed = ai.allowed_numbers(["The startup raised $1,500,000 and later $2B."])
    assert ai.new_numbers("It raised $1.5 million, then $2 billion.", allowed) == []
    assert ai.new_numbers("It raised $3 million.", allowed) == ["3 million"]


def test_cjk_and_spelled_scales():
    allowed = ai.allowed_numbers(["总参数量达3970亿，每次仅激活170亿参数，语言从119种扩展至201种",
                                  "more than a thousand pull requests"])
    assert ai.new_numbers("It activates 17 billion of 397 billion parameters, 119 to 201 languages, "
                          "over 1,000 pull requests.", allowed) == []


def test_spelled_numbers_in_input_allow_digits():
    allowed = ai.allowed_numbers(["Three labs signed the pledge."])
    assert ai.new_numbers("3 labs signed it.", allowed) == []


@pytest.mark.parametrize("bad,needle", [
    ("This revolutionary model changes everything for developers and users of the API today.", "hype"),
    ("We think GPT-5.2 is the best model OpenAI has ever shipped for developers today.", "first person"),
    ("Read more at https://openai.com/blog for the details on GPT-5.2 and pricing today.", "URL"),
    ("**GPT-5.2** is out now from OpenAI for ChatGPT Plus users and API developers today.", "Markdown"),
    ("Is GPT-5.2 the model OpenAI needed to stay ahead of rivals in the API market today?", "'?'"),
    ("OpenAI announced GPT-5.2. The post gave no further details about pricing or timing.", "talks about the input"),
])
def test_prose_problems(bad, needle):
    reasons = ai.prose_problems(bad, allowed=ai.allowed_numbers([DESC, "GPT-5.2"]), copy_sources=[])
    assert any(needle in r for r in reasons), reasons


def test_quoted_first_person_is_fine():
    assert ai.first_person('The CEO said "we are shipping today" in a post.') is None
    assert ai.first_person("US regulators opened an inquiry.") is None
    assert ai.first_person("A post on kanyilmaz.me says MCP got cheaper.") is None
    assert ai.first_person("Tell me more.") == "me"
    assert ai.first_person("GPT-6 Astra solved a World War I radio cipher.") is None
    assert ai.first_person("A post titled I Don't Like LLMs criticizes chatbots.", ["I Don't Like LLMs"]) is None
    assert ai.first_person("We think it is good.", ["I Don't Like LLMs"]) == "We"


def test_markdown_guard_allows_identifiers():
    assert not ai.has_markdown("The tracker sets a cookie named __obi under openai.com.")
    assert ai.has_markdown("This is **bold** text.")
    assert ai.has_markdown("This is __bold__ text.")


def test_summary_length_and_sentences():
    short = dict(GOOD, summary="OpenAI shipped GPT-5.2. It is faster.")
    fields, reasons, _ = summarize.validate(make_story(), short)
    assert fields is None and any("words" in r for r in reasons)


def test_thin_story_allows_short_summary():
    s = make_story(signals={"description": ""}, sources=[{"url": "https://example.com/a", "publisher": "Example",
                                                          "title": "OpenAI releases GPT-5.2"}])
    item = dict(GOOD, title="OpenAI releases GPT-5.2",
                summary="OpenAI has released GPT-5.2, its newest flagship model, according to a short report from Example that gives few other details about it.",
                key_points=["OpenAI released GPT-5.2"],
                why_it_matters="A new flagship model from OpenAI resets the bar rivals are measured against.")
    fields, reasons, _ = summarize.validate(s, item)
    assert reasons == [], reasons


def test_sentence_splitter_keeps_abbreviations():
    text = "The U.S. Commerce Department fined Acme Inc. $5 million on Monday. Shares fell 3.5% after."
    assert len(ai.sentences(text)) == 2


def test_bad_key_point_fails_first_attempt_but_is_dropped_on_retry():
    item = dict(GOOD, key_points=GOOD["key_points"] + ["Visit https://openai.com now"])
    fields, reasons, _ = summarize.validate(make_story(), item)
    assert fields is None
    fields, reasons, _ = summarize.validate(make_story(), item, salvage=True)
    assert fields is not None and len(fields["key_points"]) == 3


def test_bad_why_it_matters_is_nulled_on_retry():
    item = dict(GOOD, why_it_matters="This is a game-changer.")
    assert summarize.validate(make_story(), item)[0] is None
    fields, _, notes = summarize.validate(make_story(), item, salvage=True)
    assert fields["why_it_matters"] is None and notes


def test_domain_tags_dropped():
    assert summarize.clean_tags(["msanroman.io", "browser-use.com", "character.ai", "gpt-5.2"], []) == \
        ["character.ai", "gpt-5.2"]


def test_invalid_category_keeps_collector_value():
    fields, reasons, notes = summarize.validate(make_story(), dict(GOOD, category="sports"))
    assert reasons == [] and "category" not in fields and notes


@pytest.mark.parametrize("title,why", [
    ("You won't believe what OpenAI just shipped", "clickbait"),
    ("OpenAI ships GPT-5.2 | The Verge", "publisher"),
    ("OPENAI RELEASES GPT-5.2 TODAY", "all caps"),
    ("Openai releases gpt-5.2 with more context", "respells"),
    ("OpenAI Releases Its Newest Flagship Model With Better Memory Today", "Title Case"),
    ("OpenAI releases GPT-5.2 with a 900,000-token window", "numbers"),
])
def test_bad_titles_keep_original(title, why):
    story = make_story()
    fields, reasons, notes = summarize.validate(story, dict(GOOD, title=title))
    assert reasons == []
    # original had a trailing publisher, so the deterministic strip is used instead
    assert fields["title"] == "OpenAI releases GPT-5.2"
    assert any(why in n for n in notes), notes


def test_missing_title_rewrite_still_strips_publisher():
    fields, _, _ = summarize.validate(make_story(), dict(GOOD, title="OpenAI releases GPT-5.2 - The Verge"))
    assert fields["title"] == "OpenAI releases GPT-5.2"


# ---------------------------------------------------------------- fallback + parsing


def test_clean_text_strips_feed_boilerplate():
    raw = ('<p>Anthropic shipped a new model &amp; tools.</p> <a href="https://x.com">Read more</a> '
           'The post Anthropic ships appeared first on Some Blog.')
    assert ai.clean_text(raw) == "Anthropic shipped a new model & tools."
    hn = "Article URL: https://example.com/x Comments URL: https://news.ycombinator.com/item?id=1 Points: 12 # Comments: 3"
    assert ai.clean_text(hn) == ""


def test_fallback_truncates_at_sentence_boundary():
    long_desc = " ".join(["This is sentence number %d of a long feed description." % i for i in range(1, 20)])
    f = summarize.fallback_fields(make_story(signals={"description": long_desc}))
    assert f["ai"] is None and f["key_points"] == [] and f["why_it_matters"] is None
    assert f["summary"].endswith(".") and ai.word_count(f["summary"]) <= 70


def test_fallback_none_without_description():
    assert summarize.fallback_fields(make_story(signals={})) is None


def test_extract_json_tolerates_fences_and_chatter():
    assert ai.extract_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert ai.extract_json('Sure, here it is: {"a": [1, 2]} hope that helps') == {"a": [1, 2]}
    with pytest.raises(ai.AIError):
        ai.extract_json("no json here")


def test_none_only_chain_has_no_ai(monkeypatch):
    chain = ai.Chain("github,none", quiet=True)
    assert not chain.has_ai
    with pytest.raises(ai.AIError):
        chain.complete_json("s", "u")


def test_chain_falls_through_to_next_provider():
    class Bad(ai.Provider):
        name = "bad"

        def complete_json(self, system, user, schema_hint=None):
            raise ai.AIError("down")

    class Good(ai.Provider):
        name = "good"

        def complete_json(self, system, user, schema_hint=None):
            return {"ok": True}

    chain = ai.Chain("none", quiet=True)
    chain.providers = [Bad(), Good()]
    out, p = chain.complete_json("s", "u")
    assert out == {"ok": True} and p.name == "good"


def test_rate_limiter_day_cap():
    rl = ai.RateLimiter(per_minute=100, per_day=2)
    rl.acquire()
    rl.acquire()
    with pytest.raises(ai.AIError):
        rl.acquire()


def test_cli_output_parsing():
    import subprocess

    p = ai.CLIProvider("agy")
    ok = subprocess.CompletedProcess([], 0, stdout=json.dumps(
        {"status": "SUCCESS", "response": '{"x": 1}', "structured_output": {"x": 2}}), stderr="")
    assert p._parse(ok) == {"x": 2}
    g = ai.CLIProvider("grok")
    err = subprocess.CompletedProcess([], 1, stdout=json.dumps({"is_error": True, "result": "Usage limit reached"}), stderr="")
    with pytest.raises(ai.AIError) as e:
        g._parse(err)
    assert e.value.quota


# ---------------------------------------------------------------- file writes


def test_serialize_matches_write_story(tmp_path, monkeypatch):
    import pipeline.common as common

    monkeypatch.setattr(common, "STORIES", tmp_path)
    s = make_story(summary="x", extra_field="dropped")
    path = write_story(s)
    assert summarize.serialize(s) == path.read_text(encoding="utf-8")


def test_commit_merges_only_ai_fields(tmp_path, monkeypatch):
    import pipeline.common as common

    monkeypatch.setattr(common, "STORIES", tmp_path)
    s = make_story()
    path = write_story(s)
    old = time.time() - 120
    os.utime(path, (old, old))
    loaded = summarize.read_story(path)
    assert loaded is not None
    # the collector adds a source after we loaded the story
    on_disk = json.loads(path.read_text())
    on_disk["sources"].append({"url": "https://reuters.com/x", "publisher": "Reuters", "title": "t"})
    path.write_text(json.dumps(on_disk))
    res = summarize.commit(loaded, {"summary": "New text.", "slug": "evil", "ai": {"version": "summ-v1"}})
    assert res == "written"
    final = json.loads(path.read_text())
    assert final["summary"] == "New text." and final["slug"] == s["slug"] and len(final["sources"]) == 2


def test_fresh_files_are_left_alone(tmp_path, monkeypatch):
    import pipeline.common as common

    monkeypatch.setattr(common, "STORIES", tmp_path)
    path = write_story(make_story())
    assert summarize.read_story(path) is None  # mtime < 60 s


# ---------------------------------------------------------------- digests


def test_day_picks_are_deterministic():
    a = make_story(id="a1", importance=10, category="models")
    b = make_story(id="b2", importance=90, category="policy")
    c = make_story(id="c3", importance=50, category="models")
    top, by_cat = digest.day_picks([a, b, c])
    assert top == ["b2", "c3", "a1"]
    assert by_cat == {"models": ["c3", "a1"], "policy": ["b2"]}


def test_clean_themes_drops_unknown_and_duplicate_ids():
    themes, notes = digest.clean_themes(
        [{"name": "Open models", "story_ids": ["a", "b", "zzz"]},
         {"name": "Chips", "story_ids": ["b", "c"]},  # b already used -> only 1 id left -> dropped
         {"name": "Policy", "story_ids": ["d", "e"]}],
        ["a", "b", "c", "d", "e"])
    assert themes == [{"name": "Open models", "story_ids": ["a", "b"]}, {"name": "Policy", "story_ids": ["d", "e"]}]
    assert notes


def test_month_fallback_shape():
    stories = [make_story(id=f"s{i}", importance=i, category=["models", "policy", "hardware"][i % 3],
                          title=f"Story {i}") for i in range(12)]
    f = digest.month_fallback("2026-12", stories)
    assert f["title"].startswith("AI news in December 2026")
    assert 1 <= len(f["themes"]) <= 5
    ids = {s["id"] for s in stories}
    assert all(set(t["story_ids"]) <= ids for t in f["themes"])


# ---------------------------------------------------------------- outlook


@pytest.mark.parametrize("raw,side,score", [
    ({"side": "good", "score": 20, "why": "Cheaper access for developers."}, "good", 20),
    ({"side": "good", "score": -40, "why": "The tool enables mass surveillance."}, "bad", -40),  # side follows sign
    ({"side": "bad", "score": 0, "why": "Neutral launch with no clear harm."}, "good", 0),     # 0 counts as good
    ({"side": "bad", "score": -250, "why": "Autonomous weapons deployed in combat."}, "bad", -100),  # clamped
    ({"side": "good", "score": "35", "why": "A new drug candidate found faster."}, "good", 35),
])
def test_outlook_side_follows_score(raw, side, score):
    out, reasons = summarize.check_outlook(raw, ai.allowed_numbers([]), [])
    assert reasons == [] and out == {"side": side, "score": score, "why": raw["why"], "by": "ai"}


def test_outlook_rejections_and_salvage():
    assert summarize.check_outlook(None, set(), [])[1] == ["outlook is missing"]
    assert summarize.check_outlook({"side": "good", "score": "lots", "why": "x"}, set(), [])[0] is None
    long_why = {"side": "good", "score": 5, "why": " ".join(["word"] * 30)}
    item = dict(GOOD, outlook=long_why)
    assert summarize.validate(make_story(), item)[0] is None
    fields, _, notes = summarize.validate(make_story(), item, salvage=True)
    assert fields is not None and "outlook" not in fields and any("outlook" in n for n in notes)


def test_good_entry_has_outlook():
    fields, reasons, _ = summarize.validate(make_story(), GOOD)
    assert fields["outlook"] == {"side": "good", "score": 20, "by": "ai",
                                 "why": "A cheaper, more accurate model widens access for developers."}
    assert "outlook" in summarize.AI_FIELDS
