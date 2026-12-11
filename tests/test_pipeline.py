"""Unit tests for the deterministic pipeline: relevance, classify, cluster, canonical URLs, enrich parsing.

Run: .venv/bin/python -m pytest tests/test_pipeline.py -q   (no network needed)
"""
from datetime import datetime, timedelta, timezone

import pytest

from pipeline import classify, cluster, importance, relevance
from pipeline.common import canonical_url, url_key
from pipeline.enrich import extract
from pipeline.items import clean_title, make_candidate
from pipeline.sources_anthropic import parse_listing

UTC = timezone.utc


# ---------------------------------------------------------------- canonical URLs

@pytest.mark.parametrize("a,b", [
    ("https://www.example.com/post/?utm_source=x&utm_medium=y", "http://example.com/post"),
    ("https://example.com/a?ref=hn", "https://example.com/a"),
    ("https://arxiv.org/pdf/2501.01234v2.pdf", "https://arxiv.org/abs/2501.01234"),
    ("https://youtu.be/abc123", "https://www.youtube.com/watch?v=abc123&t=30"),
    ("https://m.example.com/news/1", "https://example.com/news/1"),
])
def test_canonical_same(a, b):
    assert canonical_url(a) == canonical_url(b)
    assert url_key(a) == url_key(b)


def test_canonical_keeps_meaningful_query():
    assert canonical_url("https://news.ycombinator.com/item?id=1") != canonical_url("https://news.ycombinator.com/item?id=2")


# ---------------------------------------------------------------- relevance

@pytest.mark.parametrize("title", [
    "OpenAI releases GPT-5",
    "The AI bubble is about to pop",
    "A.I. is coming for white-collar jobs",
    "Google Gemini 3 tops the leaderboard",
    "Claude Code now supports plugins",
    "Prompt injection in browser agents",
    "Apple Intelligence delayed again",
    "DeepSeek reportedly seeks a $250B valuation",
    "Show HN: I vibe-coded a CRM in a weekend",
    "AlphaFold 4 predicts protein complexes",
    "Nvidia GPUs sold out through 2027",
    "Training an LLM on a laptop",
])
def test_relevant_titles(title):
    assert relevance.check(title).result == "yes"


@pytest.mark.parametrize("title", [
    "Al Gore wins prize",
    "Heavy rain in Maine floods roads",
    "Ai Weiwei opens new exhibition",
    "Gemini protocol is the small web we need",
    "Claude Shannon's information theory at 75",
    "GPT partition table explained",
    "Secret agents in the CIA",
    "Postgres 18 released",
    "AIM to retire after 30 years",
])
def test_irrelevant_titles(title):
    assert relevance.check(title).result == "no"


def test_agent_alone_is_not_enough():
    assert relevance.check("Show HN: An agent framework").result == "maybe"
    assert relevance.check("Show HN: An agent framework", "A framework for building LLM agents.").result == "yes"
    assert relevance.check("Show HN: An agent framework", "Deploy build agents for CI.").result == "no"


def test_domain_hooks():
    assert relevance.check("Introducing our new thing", url="https://openai.com/index/thing").result == "yes"
    assert relevance.check("OpenAI news", url="https://www.prnewswire.com/x").result == "no"


def test_description_can_carry_general_feed_items():
    assert relevance.is_relevant("Hackers abuse new tool", "Attackers used ChatGPT and other LLM tools to write malware.")
    assert not relevance.is_relevant("Microsoft patches zero-day", "The flaw affects Exchange servers.")


# ---------------------------------------------------------------- classify

@pytest.mark.parametrize("title,desc,expected", [
    ("OpenAI releases GPT-5.2 with better benchmarks", "", "models"),
    ("Anthropic raises $13B at $183B valuation", "", "funding"),
    ("OpenAI model solves IMO problems, earning gold", "", "math"),
    ("Nvidia unveils Rubin GPU at GTC", "", "hardware"),
    ("GitLab pushes a prompt injection to every instance", "", "hacking"),
    ("A bill to provide federal oversight of frontier AI", "", "policy"),
    ("AlphaFold maps the internal wiring of the cell", "", "biology"),
    ("New scaling laws for mixture of experts", "", "research"),
    ("Waymo robotaxis expand to Miami", "", "robotics"),
    ("Waymo raises $16B", "", "funding"),
    ("Nvidia Nemotron 3 family of models", "", "models"),
    ("Why are we taking AI executives seriously?", "", "companies"),
    ("Show HN: proof of concept agent for a todo app", "", "products"),
    ("AI is wiping out entry-level tech jobs", "", "society"),
    ("8M users' AI conversations sold by privacy extensions", "", "security"),
])
def test_category(title, desc, expected):
    assert classify.category(title, desc) == expected


def test_category_fallback_and_hints():
    assert classify.category("Something happened today") == "companies"
    assert classify.category("Something happened today", hints=["security"]) == "security"


def test_longest_keyword_wins_overlap():
    sc = classify.scores("Scaling laws for reasoning")
    assert sc["research"] >= 3 and sc["policy"] == 0


def test_tags():
    t = classify.tags("OpenAI ships GPT-5.2 and Sam Altman talks AGI", "Anthropic responds with Claude Opus 4.5")
    assert t[:3] == ["openai", "gpt-5.2", "sam-altman"]
    assert "claude-opus-4.5" in t and "gpt" not in t
    assert len(classify.tags("OpenAI Anthropic Google Microsoft Meta Apple Amazon Nvidia")) == 6


# ---------------------------------------------------------------- titles

@pytest.mark.parametrize("raw,publisher,url,expected", [
    ("OpenAI launches GPT-5 | TechCrunch", "TechCrunch", "https://techcrunch.com/x", "OpenAI launches GPT-5"),
    ("Big news about AI models - The Verge", "The Verge", "https://www.theverge.com/x", "Big news about AI models"),
    ("GPT-5 - what we know so far", "", "https://example.com/x", "GPT-5 - what we know so far"),
    ("A paper on scaling [pdf]", "", "https://example.com/x.pdf", "A paper on scaling"),
    ("Show HN: Foo – a tool for X", "", "https://foo.dev", "Show HN: Foo – a tool for X"),
    ("Tom &amp; Jerry&#8217;s AI", "", "https://example.com", "Tom & Jerry’s AI"),
])
def test_clean_title(raw, publisher, url, expected):
    assert clean_title(raw, publisher, url) == expected


# ---------------------------------------------------------------- cluster

T0 = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


def cand(url, title, hours=0, **kw):
    return make_candidate(url=url, title=title, date=T0 + timedelta(hours=hours), **kw)


def test_cluster_same_canonical_url():
    idx = cluster.Index([])
    a, created_a = idx.add(cand("https://example.com/post?utm_source=x", "Some AI story", origin="hn",
                                hn_id="1", hn_points=100, hn_comments=10))
    b, created_b = idx.add(cand("http://www.example.com/post", "Some AI story (feed)", 2, feed_id="f"))
    assert created_a and not created_b and a is b
    assert len(a["sources"]) == 1 and a["signals"]["feed_ids"] == ["f"]


def test_cluster_title_similarity_and_primary_choice():
    idx = cluster.Index([])
    s, _ = idx.add(cand("https://someblog.dev/gpt5", "OpenAI launches GPT-5 with new reasoning mode", 0,
                        origin="hn", hn_id="9", hn_points=500, hn_comments=200))
    s2, created = idx.add(cand("https://openai.com/index/gpt-5", "OpenAI launches GPT-5 with a new reasoning mode", 3,
                               feed_id="openai", weight=5, official=True))
    assert not created and s is s2
    assert s["sources"][0]["url"] == "https://openai.com/index/gpt-5"   # official source becomes primary
    assert s["date"] == "2026-06-01T12:00:00Z"                          # earliest date kept
    assert s["signals"]["hn_points"] == 500


def test_cluster_contained_title_with_rare_token():
    idx = cluster.Index([])
    s, _ = idx.add(cand("https://blog.google/x", "Gemini Transcribe 1", 0))
    s2, created = idx.add(cand("https://the-decoder.com/y", "Google releases Gemini Transcribe 1 and Gemini Transcribe Live 1", 5))
    assert not created and s is s2


def test_cluster_does_not_merge_different_stories():
    idx = cluster.Index([])
    idx.add(cand("https://a.com/1", "OpenAI raises $40B at a $300B valuation", 0))
    _, created = idx.add(cand("https://b.com/2", "Anthropic raises $40B at a $300B valuation", 1))
    assert created
    _, created = idx.add(cand("https://c.com/3", "OpenAI raises $40B at a $300B valuation", 60))  # > 36 h later
    assert created


def test_cluster_against_disk_is_idempotent():
    disk = [{
        "id": "s-abc", "slug": "some-story", "title": "Some AI story", "date": "2026-06-01T12:00:00Z",
        "category": "models", "tags": [], "summary": "x", "key_points": [], "why_it_matters": None,
        "sources": [{"url": "https://example.com/post", "title": "Some AI story", "publisher": "Example",
                     "date": "2026-06-01T12:00:00Z"}],
        "image": None, "signals": {"hn_id": "1", "hn_points": 100, "hn_comments": 5, "feed_ids": [], "description": ""},
        "importance": 30, "origin": "hn", "ai": {"model": "x"}, "updated": "2026-06-01T13:00:00Z",
    }]
    idx = cluster.Index(disk)
    s, created = idx.add(cand("https://example.com/post", "Some AI story", 0, origin="hn",
                              hn_id="1", hn_points=100, hn_comments=5))
    assert not created and not s.get("_dirty") and not idx.new_stories()
    s, created = idx.add(cand("https://example.com/post", "Some AI story", 0, origin="hn",
                              hn_id="1", hn_points=250, hn_comments=40))
    assert not created and s["_dirty"] and s["signals"]["hn_points"] == 250
    assert s["slug"] == "some-story" and s["date"] == "2026-06-01T12:00:00Z"   # frozen URL parts
    # An earlier-dated source must not move an on-disk story.
    idx.add(cand("https://other.com/p", "Some AI story", -5))
    assert s["date"] == "2026-06-01T12:00:00Z"


# ---------------------------------------------------------------- importance

def test_importance_ordering():
    def story(points=None, comments=None, feeds=(), urls=("https://blog.example/x",)):
        return {"signals": {"hn_points": points, "hn_comments": comments, "feed_ids": list(feeds)},
                "sources": [{"url": u} for u in urls]}
    fmap = {"openai": {"weight": 5, "official": True}, "tc": {"weight": 4}}
    official = importance.score(story(feeds=["openai"], urls=["https://openai.com/x"]), fmap)
    desk = importance.score(story(feeds=["tc"], urls=["https://techcrunch.com/x"]), fmap)
    hn_small = importance.score(story(120, 40))
    hn_big = importance.score(story(1500, 800))
    everything = importance.score(story(1500, 800, ["openai", "tc"],
                                        ["https://openai.com/x", "https://techcrunch.com/y", "https://theverge.com/z"]), fmap)
    assert desk < official < hn_big < everything <= 100
    assert hn_small < hn_big
    assert 0 <= desk


# ---------------------------------------------------------------- enrich + scraper parsing

def test_extract_meta():
    html = """<html><head><title>T</title>
    <meta property="og:image" content="/img/hero.jpg">
    <meta property="og:site_name" content="Example News">
    <meta name="description" content="A &amp; B <b>bold</b> summary.">
    <meta property="article:published_time" content="2026-05-01T10:00:00+02:00">
    </head><body>Body text never stored</body></html>"""
    m = extract(html, "http://example.com/a/b")
    assert m["image"] == "https://example.com/img/hero.jpg"
    assert m["site_name"] == "Example News"
    assert m["description"] == "A & B bold summary."
    assert m["published"] == "2026-05-01T08:00:00Z"
    assert "Body text" not in str(m)


def test_extract_skips_logos_and_svgs():
    assert extract('<meta property="og:image" content="https://x.com/static/logo.png">', "https://x.com")["image"] is None
    assert extract('<meta property="og:image" content="https://x.com/a.svg">', "https://x.com")["image"] is None
    assert extract('<meta property="og:image" content="data:image/png;base64,AAA">', "https://x.com")["image"] is None


def test_anthropic_listing_parser():
    html = """<ul><li><a class="t" href="/news/claude-new-thing"><h3 class="x">Introducing the new thing</h3></a>
    <a href="/news/product">Product</a><div><time>Nov 20, 2026</time></div></li>
    <li><a href="/research/deep-dive"><span><h3>A research deep dive</h3></span></a><time>Oct 2, 2026</time></li></ul>"""
    rows = parse_listing(html)
    assert [r["url"] for r in rows] == ["https://www.anthropic.com/news/claude-new-thing",
                                       "https://www.anthropic.com/research/deep-dive"]
    assert rows[0]["date"].date().isoformat() == "2026-11-20"
    assert rows[1]["title"] == "A research deep dive"


# ---------------------------------------------------------------- coordinator feedback (2026-12-11)

@pytest.mark.parametrize("title,expected", [
    ("AI misses nearly one-third of breast cancers, study finds", "biology"),
    ("Scientists use AI to discover new antibiotics", "biology"),
    ("AI model predicts earthquakes, researchers say", "science"),
    ("Two House bills target open-weight AI", "policy"),
    ("Agents that wake up: how CUGA listens, acts and reports back", "products"),
    ("The transition to post-quantum cryptography is urgent", "security"),
])
def test_specific_fields_beat_generic_research_words(title, expected):
    assert classify.category(title) == expected


def test_tags_only_from_dictionary():
    assert classify.is_known_tag("openai") and classify.is_known_tag("gpt-5.2") and classify.is_known_tag("o3")
    assert classify.is_known_tag("claude-opus-4.5") and classify.is_known_tag("qwen3")
    assert not classify.is_known_tag("msanroman.io") and not classify.is_known_tag("random-word")
    assert classify.filter_tags(["OpenAI", "msanroman.io", "GPT-5", "gpt-5"]) == ["openai", "gpt-5"]


def test_as_candidate_and_find_existing_with_index():
    idx = cluster.Index([])
    s, _ = idx.add(cluster.as_candidate({"url": "https://example.com/a", "title": "Quantum chips get an AI boost",
                                         "date": "2026-06-01T10:00:00Z"}, default_origin="agent"))
    assert s["origin"] == "agent"
    hit = cluster.find_existing({"url": "https://example.com/a?utm_source=x", "title": "x",
                                 "date": "2026-06-02T10:00:00Z"}, index=idx)
    assert hit is s
    assert cluster.find_existing({"url": "https://other.org/b", "title": "Unrelated headline here",
                                  "date": "2026-06-01T11:00:00Z"}, index=idx) is None


def test_save_never_clobbers_ai_fields(tmp_path, monkeypatch):
    import json
    from pipeline import common, stories
    monkeypatch.setattr(common, "STORIES", tmp_path)
    base = {"id": "s-1", "slug": "a-story", "title": "A story", "date": "2026-06-01T10:00:00Z",
            "category": "models", "tags": [], "summary": None, "key_points": [], "why_it_matters": None,
            "sources": [{"url": "https://example.com/a", "title": "A story", "publisher": "Ex", "date": None}],
            "image": None, "signals": {"hn_points": 10}, "importance": 10, "origin": "hn", "ai": None, "updated": None}
    path = stories.save(dict(base))
    disk = json.loads(open(path).read())
    disk.update(summary="AI wrote this", title="Better title", ai={"model": "m"})       # the AI layer runs
    open(path, "w").write(json.dumps(disk))
    stale = dict(base, signals={"hn_points": 99}, importance=40, _frozen=True)        # our older in-memory copy
    stories.save(stale)
    after = json.loads(open(path).read())
    assert after["summary"] == "AI wrote this" and after["title"] == "Better title" and after["ai"]
    assert after["signals"]["hn_points"] == 99 and after["importance"] == 40
    assert stories.save(stale) is None   # nothing changed -> no rewrite


def test_url_date_conflict_ignores_non_month_paths():
    from pipeline.import_research import url_date_conflict
    assert url_date_conflict("https://example.com/2025/31/story", "2025-03") is False  # 31 is not a month
    assert url_date_conflict("https://example.com/2025/03/story", "2025-03") is False
    assert url_date_conflict("https://example.com/2023/07/story", "2025-03") is True
