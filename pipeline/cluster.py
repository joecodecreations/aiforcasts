"""Duplicate merging: candidates -> stories, checked against every story already on disk.

Same story when:
  * the canonical URL (common.url_key) matches any source of a story, or
  * the titles match (story title or any source title), dates within 36 h, and the two titles don't
    name disjoint sets of known entities ("OpenAI raises" vs "Anthropic raises"). Titles match when
      - title_similarity (token Jaccard) >= 0.55, or
      - the shorter title (>= 2 tokens) is fully contained in the other and they share a rare token
        ("Gemini Transcribe 1" vs "Google releases Gemini Transcribe 1 and ... Live 1"), or
      - they share >= 5 tokens covering >= 60% of the shorter title (two outlets' wordings of one story).

Merging adds the candidate as an extra source. The primary source (sources[0]) is the highest-ranked
one: official lab/company > major outlet or strong feed (weight >= 4) > anything else (HN-linked blog).

Stories already on disk are frozen where it matters for URLs: id, date and slug never change (the
page URL is /news/YYYY/MM/DD/slug/). New stories in this run keep the earliest source date and take
the title of their primary source.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta

from . import classify, domains
from .common import iso, parse_iso, slugify, title_similarity, title_tokens, unique_slug, url_key

SIMILARITY = 0.55
WINDOW = timedelta(hours=36)

# Tokens too common in AI headlines to prove two titles are the same story on their own.
COMMON = set("""
ai openai google anthropic microsoft meta apple amazon nvidia xai deepseek mistral alibaba qwen model models
llm llms chatgpt claude gemini gpt grok llama agent agents agentic launches launch launched releases release
released announces announced introduces introducing unveils new first open source open-source data code
coding app apps tool tools update updates use using users people company companies tech now gets get make
makes way ways year today show hn ask us uk eu china trump government billion million ceo study research
researchers paper week day time world big more says new free top best next out off back team plan plans
""".split())


def title_match(a: str, b: str) -> float:
    """Similarity score; >= SIMILARITY means same story."""
    j = title_similarity(a, b)
    if j >= SIMILARITY:
        return j
    ta, tb = title_tokens(a), title_tokens(b)
    if not ta or not tb:
        return j
    shared = ta & tb
    short = min(len(ta), len(tb))
    rare = [t for t in shared if t not in COMMON and len(t) >= 4 and not t.isdigit()]
    if short >= 2 and len(shared) == short and rare:
        return SIMILARITY
    if len(shared) >= 5 and len(shared) / short >= 0.6:
        return SIMILARITY
    return j


def as_candidate(c: dict, default_origin: str = "agent") -> dict:
    """Normalize a loose dict {url, title, date (datetime or ISO str), publisher?, description?, ...}
    into a pipeline candidate (items.make_candidate). Already-normalized candidates pass through."""
    from .items import make_candidate, parse_dt
    if isinstance(c.get("date"), datetime) and "ai_only" in c and "hn_id" in c:
        return c
    kw = {k: v for k, v in c.items() if k in (
        "url", "title", "publisher", "origin", "feed_id", "weight", "ai_only", "official", "category_hint",
        "hn_id", "hn_points", "hn_comments", "description", "image")}
    kw["date"] = parse_dt(c.get("date"))
    kw.setdefault("origin", default_origin)
    if kw["date"] is None:
        raise ValueError(f"candidate needs a date: {c.get('url')}")
    return make_candidate(**kw)


_disk_index: "Index | None" = None


def find_existing(candidate: dict, index: "Index | None" = None) -> dict | None:
    """The story already on disk that this candidate belongs to (same canonical URL, or a matching
    title within 36 h), else None. candidate: {url, title, date, publisher?}. With no index, the
    story files are loaded once and cached for later calls (pass an Index you keep up to date if
    you are also adding stories)."""
    global _disk_index
    if index is None:
        if _disk_index is None:
            from .common import load_stories
            _disk_index = Index(load_stories())
        index = _disk_index
    return index.find(as_candidate(candidate))


def source_from(c: dict) -> dict:
    return {"url": c["url"], "title": c["title"], "publisher": c.get("publisher") or "",
            "date": iso(c["date"]) if c.get("date") else None}


def candidate_rank(c: dict) -> int:
    if c.get("official") and c.get("origin") != "hn":
        return 3
    return domains.source_rank(c["url"], int(c.get("weight") or 0))


class Index:
    def __init__(self, stories: list[dict] | None = None):
        self.by_url: dict[str, dict] = {}
        self.by_day: dict[str, list[dict]] = defaultdict(list)
        self.taken: set[str] = set()
        self.stories: list[dict] = []
        for s in stories or []:
            if s.get("origin") == "sample-fixture":   # site-dev fixtures are not real news
                continue
            s["_frozen"] = True
            s.setdefault("_ranks", {})
            self._add(s)

    # ------------------------------------------------------------ indexing
    def _add(self, s: dict) -> None:
        self.stories.append(s)
        for src in s.get("sources") or []:
            if src.get("url"):
                self.by_url.setdefault(url_key(src["url"]), s)
        self.by_day[s["date"][:10]].append(s)
        if s.get("slug"):
            self.taken.add(f"{s['date'][:10]}/{s['slug']}")

    def _reindex_day(self, s: dict, old_day: str) -> None:
        if old_day != s["date"][:10]:
            self.by_day[old_day] = [x for x in self.by_day[old_day] if x is not s]
            self.by_day[s["date"][:10]].append(s)

    # ------------------------------------------------------------ lookup
    def find(self, c: dict) -> dict | None:
        hit = self.by_url.get(url_key(c["url"]))
        if hit is not None:
            return hit
        if not c.get("date") or not c.get("title"):
            return None
        d: datetime = c["date"]
        best, best_sim = None, 0.0
        cand_tags = None
        for delta in (-2, -1, 0, 1, 2):
            day = (d + timedelta(days=delta)).strftime("%Y-%m-%d")
            for s in self.by_day.get(day, ()):
                if abs(parse_iso(s["date"]) - d) > WINDOW:
                    continue
                titles = [s.get("title") or ""] + [x.get("title") or "" for x in s.get("sources") or []]
                sim = max(title_match(c["title"], t) for t in titles)
                if sim < SIMILARITY or sim <= best_sim:  # ties: first (oldest-indexed) story wins
                    continue
                if cand_tags is None:
                    cand_tags = set(classify.tags(c["title"], "", limit=20))
                story_tags = set(classify.tags(s.get("title") or "", "", limit=20))
                if cand_tags and story_tags and not (cand_tags & story_tags):
                    continue
                best, best_sim = s, sim
        return best

    # ------------------------------------------------------------ add / merge
    def add(self, c: dict) -> tuple[dict, bool]:
        """Add a candidate. Returns (story, created)."""
        s = self.find(c)
        if s is None:
            s = new_story(c)
            self._add(s)
            return s, True
        old_day = s["date"][:10]
        if merge(s, c):
            s["_dirty"] = True
        self._reindex_day(s, old_day)
        for src in s["sources"]:
            self.by_url.setdefault(url_key(src["url"]), s)
        return s, False

    def new_stories(self) -> list[dict]:
        return [s for s in self.stories if not s.get("_frozen")]

    def changed_existing(self) -> list[dict]:
        return [s for s in self.stories if s.get("_frozen") and s.get("_dirty")]

    def assign_slug(self, s: dict) -> str:
        if not s.get("slug"):
            s["slug"] = unique_slug(slugify(s["title"]), s["date"], self.taken)
        return s["slug"]


def new_story(c: dict) -> dict:
    key = url_key(c["url"])
    return {
        "id": "s-" + key,
        "slug": None,
        "title": c["title"],
        "date": iso(c["date"]),
        "category": None,
        "tags": [],
        "summary": None,
        "key_points": [],
        "why_it_matters": None,
        "sources": [source_from(c)],
        "image": c.get("image"),
        "signals": {
            "hn_id": c.get("hn_id"),
            "hn_points": c.get("hn_points"),
            "hn_comments": c.get("hn_comments"),
            "feed_ids": [c["feed_id"]] if c.get("feed_id") else [],
            "description": c.get("description") or "",
        },
        "importance": 0,
        "origin": c.get("origin") or "rss",
        "ai": None,
        "updated": None,
        "_frozen": False,
        "_ranks": {key: candidate_rank(c)},
        "_images": [c["image"]] if c.get("image") else [],
    }


def merge(s: dict, c: dict) -> bool:
    """Fold candidate c into story s. Returns True if anything changed."""
    changed = False
    sig = s.setdefault("signals", {})
    ranks = s.setdefault("_ranks", {})
    key = url_key(c["url"])
    keys = [url_key(x["url"]) for x in s["sources"]]
    rank = candidate_rank(c)
    if key not in keys:
        src = source_from(c)
        primary_rank = ranks.get(keys[0]) or domains.source_rank(s["sources"][0]["url"])
        if rank > primary_rank:
            s["sources"].insert(0, src)
            if not s.get("_frozen"):
                s["title"] = c["title"]
        else:
            s["sources"].append(src)
        ranks[key] = rank
        changed = True
    else:
        ranks[key] = max(ranks.get(key, 0), rank)
        i = keys.index(key)
        if not s["sources"][i].get("date") and c.get("date"):
            s["sources"][i]["date"] = iso(c["date"])
            changed = True
    if c.get("hn_id"):
        if (c.get("hn_points") or 0) > (sig.get("hn_points") or 0) or not sig.get("hn_id"):
            if (sig.get("hn_id"), sig.get("hn_points"), sig.get("hn_comments")) != (c["hn_id"], c["hn_points"], c["hn_comments"]):
                sig["hn_id"], sig["hn_points"], sig["hn_comments"] = c["hn_id"], c["hn_points"], c["hn_comments"]
                changed = True
        elif sig.get("hn_id") == c["hn_id"] and (c.get("hn_comments") or 0) > (sig.get("hn_comments") or 0):
            sig["hn_comments"] = c["hn_comments"]
            changed = True
    if c.get("feed_id") and c["feed_id"] not in (sig.get("feed_ids") or []):
        sig.setdefault("feed_ids", []).append(c["feed_id"])
        changed = True
    if not sig.get("description") and c.get("description"):
        sig["description"] = c["description"]
        changed = True
    if c.get("image"):
        s.setdefault("_images", []).append(c["image"])
    if not s.get("_frozen") and c.get("date"):
        if c["date"] < parse_iso(s["date"]):
            s["date"] = iso(c["date"])
            changed = True
    return changed
