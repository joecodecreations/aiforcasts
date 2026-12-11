"""RSS/Atom collection for the curated sources in config/feeds.yaml.

python -m pipeline.feeds --check     # fetch every feed, print item counts / freshness
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import sys
from datetime import datetime, timedelta

import feedparser

from . import net
from .common import load_yaml, now_utc
from .items import make_candidate, parse_dt

FEED_ACCEPT = "application/rss+xml, application/atom+xml, application/xml;q=0.9, text/xml;q=0.8, */*;q=0.5"


def load_feeds() -> list[dict]:
    feeds = (load_yaml("feeds.yaml") or {}).get("feeds") or []
    for f in feeds:
        f.setdefault("ai_only", False)
        f.setdefault("weight", 3)
        f.setdefault("official", False)
        f.setdefault("category", None)
    return feeds


def feeds_by_id() -> dict[str, dict]:
    return {f["id"]: f for f in load_feeds()}


def _entry_image(e) -> str | None:
    for key in ("media_content", "media_thumbnail"):
        for m in e.get(key) or []:
            u = m.get("url")
            if u and (m.get("medium") in (None, "image") or key == "media_thumbnail"):
                return u
    for l in e.get("links") or []:
        if l.get("rel") == "enclosure" and str(l.get("type", "")).startswith("image/"):
            return l.get("href")
    return None


def fetch_feed(feed: dict, timeout: float = 20.0) -> tuple[list[dict], str | None]:
    """Return (candidates, error). Candidates carry no window filter yet."""
    try:
        resp = net.fetch(feed["url"], timeout=timeout, max_bytes=8_000_000, accept=FEED_ACCEPT, retries=2)
    except Exception as e:  # noqa: BLE001 - report and move on, one bad feed never stops a run
        return [], f"{type(e).__name__}: {e}"
    parsed = feedparser.parse(resp.body)
    if not parsed.entries:
        return [], "no entries" + (f" ({parsed.get('bozo_exception')})" if parsed.get("bozo") else "")
    out = []
    for e in parsed.entries:
        url = e.get("link") or ""
        if not url and e.get("id", "").startswith("http"):
            url = e["id"]
        title = e.get("title") or ""
        if not url or not title:
            continue
        date = parse_dt(e.get("published_parsed") or e.get("updated_parsed")) \
            or parse_dt(e.get("published") or e.get("updated"))
        desc = e.get("summary") or ""
        if not desc and e.get("content"):
            desc = e["content"][0].get("value", "")
        img = _entry_image(e)
        out.append(make_candidate(
            url=url.strip(), title=title, date=date, origin="rss", feed_id=feed["id"],
            weight=int(feed.get("weight", 3)), ai_only=bool(feed.get("ai_only")),
            official=bool(feed.get("official")), category_hint=feed.get("category"),
            description=desc[:4000],
            image={"url": img, "alt": "", "credit": ""} if img else None,
        ))
    return out, None


def collect(since: datetime, until: datetime | None = None, feeds: list[dict] | None = None,
            workers: int = 8) -> tuple[list[dict], dict]:
    """Fetch all feeds concurrently; keep items dated inside [since, until]. Undated items are kept
    with date=None (ingest fills the date from the article page or drops them)."""
    feeds = feeds if feeds is not None else load_feeds()
    until = until or now_utc() + timedelta(hours=1)
    items, report = [], {}
    with cf.ThreadPoolExecutor(workers) as ex:
        futs = {ex.submit(fetch_feed, f): f for f in feeds}
        for fut in cf.as_completed(futs):
            f = futs[fut]
            cands, err = fut.result()
            kept = [c for c in cands if c["date"] is None or since <= c["date"] <= until]
            report[f["id"]] = {"items": len(cands), "in_window": len(kept), "error": err}
            items.extend(kept)
    return items, report


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--check", action="store_true", help="fetch every feed and print status")
    ap.add_argument("--hours", type=float, default=24 * 7)
    args = ap.parse_args(argv)
    since = now_utc() - timedelta(hours=args.hours)
    items, report = collect(since)
    bad = 0
    for fid, r in sorted(report.items()):
        flag = "OK " if not r["error"] and r["items"] else "BAD"
        bad += flag == "BAD"
        print(f"{flag} {fid:22} items={r['items']:4} last{args.hours:.0f}h={r['in_window']:3} {r['error'] or ''}")
    print(f"{len(items)} items in window, {bad} bad feeds")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
