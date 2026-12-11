"""Hacker News via the Algolia API (https://hn.algolia.com/api).

Two ways to pull stories for a time window, unioned by objectID:
  * sweep: every story in the window with points >= N (search_by_date + numericFilters), split
    recursively if a window holds more than Algolia's 1000-hit cap. This is a superset of any
    keyword query, so the local relevance filter decides what is AI news.
  * terms: keyword queries (AI, LLM, OpenAI, ...) for the same window. Cheap insurance that the
    sweep missed nothing; used by ingest, off for the backfill (one request per day there).

Polite: <= 3 requests/second across threads, retries with backoff on 429/5xx, identifying UA.

python -m pipeline.hn --hours 24 --min-points 40      # print relevant stories in the last day
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

from . import net, relevance
from .common import now_utc
from .items import make_candidate

API = "https://hn.algolia.com/api/v1"
LIMITER = net.RateLimiter(3.0)
HITS_CAP = 1000

TERMS = [
    "AI", "LLM", "GPT", "OpenAI", "Anthropic", "Claude", "Gemini", "DeepMind", "Llama", "Mistral",
    "DeepSeek", "Qwen", "Nvidia", "machine learning", "neural", "language model", "agent", "agentic",
    "Copilot", "Grok", "xAI", "AlphaFold", "prompt injection", "jailbreak", "ChatGPT", "Codex",
    "Hugging Face", "diffusion", "AGI", "Cursor", "vibe coding", "MCP", "inference", "transformer",
]

ASK_HN_MIN_POINTS = 500   # text posts (no URL) are kept only above this


def _get(endpoint: str, params: dict) -> dict:
    url = f"{API}/{endpoint}?{urlencode(params)}"
    resp = net.fetch(url, timeout=30, max_bytes=20_000_000, accept="application/json",
                     retries=5, backoff=2.0, limiter=LIMITER)
    return json.loads(resp.body)


def _numeric(start: int, end: int, min_points: int) -> str:
    return f"created_at_i>={start},created_at_i<{end},points>={min_points}"


def sweep(start: int, end: int, min_points: int) -> list[dict]:
    """All stories with created_at in [start, end) and points >= min_points."""
    params = {"tags": "story", "hitsPerPage": HITS_CAP, "numericFilters": _numeric(start, end, min_points)}
    data = _get("search_by_date", params)
    if data.get("nbHits", 0) > HITS_CAP and end - start > 600:
        mid = (start + end) // 2
        return sweep(start, mid, min_points) + sweep(mid, end, min_points)
    hits = list(data.get("hits") or [])
    page, pages = 1, int(data.get("nbPages") or 1)
    while page < pages and len(hits) < HITS_CAP:
        more = _get("search_by_date", {**params, "page": page})
        hits.extend(more.get("hits") or [])
        page += 1
    return hits


def term_search(start: int, end: int, min_points: int, terms=TERMS) -> list[dict]:
    out = []
    for t in terms:
        data = _get("search", {"query": t, "tags": "story", "hitsPerPage": 200,
                               "numericFilters": _numeric(start, end, min_points)})
        out.extend(data.get("hits") or [])
    return out


def hit_to_candidate(h: dict) -> dict | None:
    title = h.get("title") or ""
    if not title:
        return None
    points = int(h.get("points") or 0)
    url = h.get("url") or ""
    hn_id = str(h.get("objectID") or h.get("story_id") or "")
    desc = h.get("story_text") or ""   # submitter's text, if any: description fallback when the page has none
    if not url:
        # Ask HN / text post: keep only very popular ones; link the discussion.
        if points < ASK_HN_MIN_POINTS or not hn_id:
            return None
        url = f"https://news.ycombinator.com/item?id={hn_id}"
    created = datetime.fromtimestamp(int(h.get("created_at_i") or 0), timezone.utc)
    return make_candidate(
        url=url, title=title, date=created, origin="hn", feed_id=None, weight=0,
        hn_id=hn_id, hn_points=points, hn_comments=int(h.get("num_comments") or 0), description=desc,
    )


def collect(since: datetime, until: datetime, min_points: int, use_terms: bool = False) -> list[dict]:
    """Union of sweep (+ term queries) for the window, deduped by objectID, as candidates.
    No relevance filtering here; callers decide (ingest / backfill)."""
    start, end = int(since.timestamp()), int(until.timestamp())
    hits = sweep(start, end, min_points)
    if use_terms:
        hits += term_search(start, end, min_points)
    by_id: dict[str, dict] = {}
    for h in hits:
        oid = str(h.get("objectID"))
        if oid not in by_id or int(h.get("points") or 0) > int(by_id[oid].get("points") or 0):
            by_id[oid] = h
    out = []
    for h in by_id.values():
        c = hit_to_candidate(h)
        if c:
            out.append(c)
    out.sort(key=lambda c: -c["hn_points"])
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="List relevant HN stories for a window")
    ap.add_argument("--hours", type=float, default=24)
    ap.add_argument("--min-points", type=int, default=40)
    ap.add_argument("--terms", action="store_true")
    ap.add_argument("--all", action="store_true", help="show non-relevant too")
    args = ap.parse_args(argv)
    until = now_utc()
    cands = collect(until - timedelta(hours=args.hours), until, args.min_points, args.terms)
    n = 0
    for c in cands:
        v = relevance.check(c["title"], c["description"], c["url"])
        if v.result != "no" or args.all:
            n += v.result == "yes"
            print(f"{c['hn_points']:5} {v.result:5} {c['title'][:90]:90} {c['url'][:60]}  [{v.reason}]")
    print(f"{len(cands)} stories, {n} relevant")
    return 0


if __name__ == "__main__":
    sys.exit(main())
