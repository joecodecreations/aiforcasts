"""Anthropic has no RSS feed. Deterministic scrape of the server-rendered listing pages
(https://www.anthropic.com/news, /research, /engineering): title, URL, date. No JS needed.

python -m pipeline.sources_anthropic          # print what it finds
If the markup changes and nothing parses, collect() returns [] and reports the error; ingest goes on.
"""
from __future__ import annotations

import html
import re
import sys
from datetime import datetime

from . import net
from .items import make_candidate, parse_dt

BASE = "https://www.anthropic.com"
PAGES = ["/news", "/research", "/engineering"]
# Category/index slugs that are listing filters, not articles.
SKIP_SLUGS = {"announcements", "features", "product", "policy", "research", "security", "partnerships",
              "societal-impacts", "interpretability", "alignment", "economic-research", "engineering",
              "news", "customer-stories", "events", "company", "education", "frontier-red-team"}

_ANCHOR = re.compile(r'<a\b[^>]*href="(?:https://www\.anthropic\.com)?/(news|research|engineering)/([a-z0-9][a-z0-9-]*)"[^>]*>(.*?)</a>',
                     re.S | re.I)
_HEADING = re.compile(r"<h[1-6][^>]*>(.*?)</h[1-6]>", re.S | re.I)
_TIME = re.compile(r"<time[^>]*>([^<]{6,40})</time>", re.I)
_DATE_TEXT = re.compile(r"\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.? \d{1,2}, \d{4}\b")
_TAGS = re.compile(r"<[^>]+>")


def _text(fragment: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(_TAGS.sub(" ", fragment))).strip()


def parse_listing(page_html: str) -> list[dict]:
    """[{url, title, date}] from one listing page, in page order, deduped by URL."""
    seen: dict[str, dict] = {}
    for m in _ANCHOR.finditer(page_html):
        section, slug, inner = m.group(1), m.group(2), m.group(3)
        if slug in SKIP_SLUGS:
            continue
        h = _HEADING.search(inner)
        if not h:
            continue
        title = _text(h.group(1))
        if len(title) < 8:
            continue
        url = f"{BASE}/{section}/{slug}"
        if url in seen and seen[url]["date"]:
            continue
        # Date: the first <time> after the anchor inside the same card; else the nearest one before it.
        window = page_html[m.end(): m.end() + 2500]
        t = _TIME.search(window) or _DATE_TEXT.search(_text(window[:1500]))
        date = None
        if t:
            date = parse_dt(t.group(1) if t.re is _TIME else t.group(0))
        if date is None:
            back = page_html[max(0, m.start() - 1500): m.start()]
            ts = _TIME.findall(back)
            if ts:
                date = parse_dt(ts[-1])
        seen[url] = {"url": url, "title": title, "date": date}
    return list(seen.values())


def collect(since: datetime | None = None) -> tuple[list[dict], str | None]:
    out, errors = {}, []
    for path in PAGES:
        try:
            resp = net.fetch(BASE + path, timeout=15, max_bytes=3_000_000, retries=2)
        except Exception as e:  # noqa: BLE001
            errors.append(f"{path}: {type(e).__name__}: {e}")
            continue
        for row in parse_listing(resp.text()):
            if row["date"] is None:
                continue
            if since and row["date"] < since:
                continue
            out.setdefault(row["url"], row)
    cands = [make_candidate(url=r["url"], title=r["title"], date=r["date"], origin="rss",
                            feed_id="anthropic", weight=5, ai_only=True, official=True,
                            publisher="Anthropic") for r in out.values()]
    if not cands and errors:
        return [], "; ".join(errors)
    return cands, ("; ".join(errors) or None)


def main() -> int:
    cands, err = collect()
    for c in sorted(cands, key=lambda c: c["date"], reverse=True):
        print(c["date"].date(), c["url"], "|", c["title"])
    print(len(cands), "items", err or "")
    return 0 if cands else 1


if __name__ == "__main__":
    sys.exit(main())
