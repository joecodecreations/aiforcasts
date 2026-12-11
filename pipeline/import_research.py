"""Import agent research rows (data/research/raw/*.jsonl) as stories — only what checks out.

Every row an agent proposed must pass, deterministically:
  1. a valid field (category slug), http(s) URL and YYYY-MM-DD date;
  2. the URL loads (HTTP 2xx/3xx HTML page) — hallucinated links die here;
  3. the date fits: the page's own published date (if it has one) must fall within the
     research month +/- 7 days, and is then used instead of the agent's date; with no
     page date, the URL must not carry a different year/month (/2024/...);
  4. it's about AI (relevance rules on the page title + description);
  5. it isn't already a story (cluster.Index: same URL or same event within 36 h),
     in which case the URL is merged in as an extra source instead.
The headline comes from the publisher's page (og:title), not the agent. The AI layer
rewrites it later like every other story.

    python -m pipeline.import_research [--dry-run] [--months 2026-03..2026-05]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from datetime import date, datetime, timedelta, timezone

from . import classify, cluster, enrich, feeds, items, relevance, stories
from .common import DATA, category_slugs, load_stories, parse_iso
from .research import month_bounds, month_range

RAW = DATA / "research" / "raw"
SLACK = timedelta(days=7)
AGENT_MIN_IMPORTANCE = 50   # research rows are a month's most significant events in their field


def load_rows(months: set[str] | None) -> list[dict]:
    rows = []
    for p in sorted(RAW.glob("*.jsonl")):
        month = p.name[:7]
        if months and month not in months:
            continue
        for line in p.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                continue
            r.setdefault("_month", month)
            r.setdefault("_field", p.stem[8:])
            rows.append(r)
    return rows


def url_date_conflict(url: str, month: str) -> bool:
    y, m = month.split("-")
    my = re.search(r"/(20\d\d)/(0[1-9]|1[0-2])/", url)  # /2025/31/ is a day or an id, not a month
    if my:
        when = date(int(my.group(1)), int(my.group(2)), 15)
        lo, hi = month_bounds(month)
        return not (lo - SLACK <= when <= hi + SLACK + timedelta(days=15))
    yy = re.search(r"/(20\d\d)/", url)
    return bool(yy and yy.group(1) not in (y, str(int(y) - 1 if m == "01" else y), str(int(y) + 1 if m == "12" else y)))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--months", help="YYYY-MM or YYYY-MM..YYYY-MM (default: all raw files)")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    months = set(month_range(a.months)) if a.months else None
    valid = set(category_slugs())
    rows = load_rows(months)
    stats = Counter(rows=len(rows))

    ok: list[tuple[dict, dict]] = []
    for r in rows:
        field = r.get("category") if r.get("category") in valid else r.get("_field")
        url = (r.get("url") or "").strip()
        if field not in valid or not url.startswith(("http://", "https://")):
            stats["bad_row"] += 1
            continue
        try:
            claimed = datetime.strptime(str(r.get("date"))[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except ValueError:
            stats["bad_date"] += 1
            continue
        r["_cat"] = field
        r["_claimed"] = claimed
        ok.append((r, {}))

    entries = enrich.enrich_many([r["url"] for r, _ in ok], workers=12, per_domain=2)
    generic = enrich.generic_images()
    fmap = feeds.feeds_by_id()
    index = cluster.Index(load_stories())
    accepted, rejected = [], []
    for r, _ in ok:
        from .common import url_key
        e = entries.get(url_key(r["url"])) or {}
        month = r["_month"]
        lo, hi = month_bounds(month)
        lo_dt = datetime.combine(lo, datetime.min.time(), timezone.utc) - SLACK
        hi_dt = datetime.combine(hi, datetime.max.time(), timezone.utc) + SLACK
        status = e.get("status") or 0
        if e.get("error") or not (200 <= int(status) < 400):
            stats["url_failed"] += 1
            rejected.append((r, f"url {status} {e.get('error') or ''}"[:80]))
            continue
        when = r["_claimed"]
        if e.get("published"):
            pub = parse_iso(e["published"])
            if not (lo_dt <= pub <= hi_dt):
                stats["date_mismatch"] += 1
                rejected.append((r, f"page date {e['published'][:10]} outside {month}"))
                continue
            when = pub
        elif url_date_conflict(r["url"], month):
            stats["date_mismatch"] += 1
            rejected.append((r, "url date outside month"))
            continue
        if not (lo_dt <= when <= hi_dt):
            stats["date_mismatch"] += 1
            rejected.append((r, "claimed date outside month"))
            continue
        page_title = e.get("og_title") or ""
        title = page_title if len(page_title) >= 12 else (r.get("title") or "")
        desc = e.get("description") or ""
        agent_title = r.get("title") or ""
        on_field = classify.scores(f"{title} {agent_title}", desc).get(r["_cat"], 0) > 0
        if not (relevance.is_relevant(title, desc, r["url"]) or relevance.is_relevant(agent_title, desc, r["url"])
                or on_field):
            # The query was "AI in <field>"; a page that matches neither AI terms nor the field drifted.
            stats["not_ai"] += 1
            rejected.append((r, "not about AI or the field"))
            continue
        c = items.make_candidate(
            url=r["url"], title=title, publisher=r.get("publisher") or "", date=when, origin="agent",
            category_hint=r["_cat"], description=desc, weight=3,
        )
        story, created = index.add(c)
        if created:
            story["_research_cat"] = r["_cat"] if on_field else None
            stats["new"] += 1
        else:
            stats["merged"] += 1
        accepted.append((r, story))

    new = [s for s in index.new_stories()]
    for s in new:
        stories.finalize_new(s, entries, generic, fmap)
        # Keep the field the agent searched only when the story's own text supports it;
        # otherwise the deterministic classifier's pick stands (DeepSeek-V3.2 -> models, not math).
        s["category"] = s.pop("_research_cat", None) or s["category"]
        s["importance"] = max(int(s.get("importance") or 0), AGENT_MIN_IMPORTANCE)
    changed = [s for s in index.changed_existing()]
    for s in changed:
        stories.refresh_existing(s, fmap)

    if not a.dry_run:
        for s in sorted(new, key=lambda s: (s["date"], s["id"])):
            stories.save(s, index)
        for s in changed:
            stories.save(s)
        log = DATA / "research" / "import_log.jsonl"
        with open(log, "a", encoding="utf-8") as f:
            for r, why in rejected:
                f.write(json.dumps({"month": r["_month"], "field": r.get("_field"), "url": r.get("url"),
                                    "title": r.get("title"), "rejected": why}, ensure_ascii=False) + "\n")
    stats["written_new"] = len(new)
    stats["updated_existing"] = len(changed)
    print(json.dumps(dict(stats)))
    if a.dry_run:
        for s in new[:15]:
            print(f"  + {s['date'][:10]} {s['category']:<10} {s['title'][:90]}")
        for r, why in rejected[:15]:
            print(f"  - {r['_month']} {r.get('_field'):<10} {why:<40} {(r.get('title') or '')[:60]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
