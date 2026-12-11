"""Ingest the latest AI news: feeds + Anthropic + Hacker News -> story files (summary left null).

python -m pipeline.ingest --since-hours 14 [--dry-run] [--limit N] [--floor 20] [--hn-min-points 40]

Steps: collect -> normalize -> relevance -> cluster against disk -> enrich new stories ->
classify -> importance -> drop new stories under the importance floor (a lower floor for up to 2
stories per look-back window per specialist field: math, biology, science, security, hacking, policy, robotics,
chips) -> write.
Idempotent: a second run over the same window adds nothing (it may refresh HN numbers or add a
newly-seen source to an existing story). Prints one JSON line of stats at the end.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import timedelta

from . import cluster, domains, enrich, feeds, hn, relevance, sources_anthropic, stories
from .common import iso, load_stories, now_utc, url_key
from .items import parse_dt

DEFAULT_FLOOR = 20
# Specialist desks (Quanta, Nature, ScienceDaily, security feeds) rarely get a second source or an HN
# thread, so a story in one of these fields only needs the specialist floor; at most
# SPECIALIST_MAX_PER_RUN per category get in that way per look-back window (best first). Stories
# already on disk from the same window count against it, so re-running adds nothing.
SPECIALIST_CATEGORIES = ("math", "biology", "science", "security", "hacking", "legal", "policy", "robotics", "hardware")
SPECIALIST_FLOOR = 12
SPECIALIST_MAX_PER_RUN = 2
SPECIALIST_MIN_FEED_WEIGHT = 3   # tutorial/case-study feeds (weight 1-2) don't get the lower floor


def _filter_relevant(cands: list[dict], stats: dict) -> list[dict]:
    keep, maybe = [], []
    for c in cands:
        if domains.is_blocked(c["url"]):
            stats["dropped_blocked"] += 1
            continue
        if c["ai_only"]:
            keep.append(c)
            continue
        v = relevance.check(c["title"], c["description"], c["url"])
        if v.result == "yes":
            keep.append(c)
        elif v.result == "maybe":
            maybe.append(c)
        else:
            stats["dropped_irrelevant"] += 1
    if maybe:
        entries = enrich.enrich_many([c["url"] for c in maybe])
        for c in maybe:
            e = entries.get(url_key(c["url"])) or {}
            desc = e.get("description") or ""
            if relevance.check(c["title"], desc, c["url"]).result == "yes":
                if not c["description"]:
                    c["description"] = desc
                keep.append(c)
            else:
                stats["dropped_irrelevant"] += 1
    stats["relevant"] = len(keep)
    return keep


def _fill_dates(cands: list[dict], since, until, stats: dict) -> list[dict]:
    undated = [c for c in cands if c["date"] is None]
    if undated:
        entries = enrich.enrich_many([c["url"] for c in undated])
        for c in undated:
            e = entries.get(url_key(c["url"])) or {}
            c["date"] = parse_dt(e.get("published"))
    out = []
    for c in cands:
        if c["date"] is None or not (since <= c["date"] <= until):
            stats["dropped_undated_or_old"] += 1
            continue
        out.append(c)
    return out


def run(since_hours: float = 14, dry_run: bool = False, limit: int | None = None,
        floor: int = DEFAULT_FLOOR, hn_min_points: int = 40, use_terms: bool = True,
        skip_hn: bool = False, skip_feeds: bool = False) -> dict:
    t0 = time.time()
    until = now_utc()
    since = until - timedelta(hours=since_hours)
    stats = {"since": since.isoformat(), "feed_items": 0, "anthropic_items": 0, "hn_items": 0,
             "dropped_blocked": 0, "dropped_irrelevant": 0, "dropped_undated_or_old": 0, "relevant": 0,
             "new_candidates": 0, "below_floor": 0, "specialist_kept": 0, "new_written": 0, "existing_updated": 0,
             "feed_errors": [], "dry_run": dry_run}
    fmap = feeds.feeds_by_id()
    cands: list[dict] = []
    if not skip_feeds:
        items, report = feeds.collect(since, until + timedelta(hours=1))
        stats["feed_items"] = len(items)
        stats["feed_errors"] = sorted(fid for fid, r in report.items() if r["error"])
        cands += items
        anth, err = sources_anthropic.collect(since)
        stats["anthropic_items"] = len(anth)
        if err:
            stats["feed_errors"].append("anthropic")
        cands += anth
    if not skip_hn:
        hn_items = hn.collect(since, until, hn_min_points, use_terms=use_terms)
        stats["hn_items"] = len(hn_items)
        cands += hn_items

    cands = _filter_relevant(cands, stats)
    cands = _fill_dates(cands, since - timedelta(hours=1), until + timedelta(hours=1), stats)
    # Stable order: oldest first, best-ranked source first within the same minute.
    cands.sort(key=lambda c: (c["date"], -cluster.candidate_rank(c), c["url"]))

    index = cluster.Index(load_stories())
    for c in cands:
        index.add(c)
    new = index.new_stories()
    stats["new_candidates"] = len(new)

    entries = stories.primary_entries(new)
    generic = enrich.generic_images()
    for s in new:
        stories.finalize_new(s, entries, generic, fmap)
    keep = [s for s in new if s["importance"] >= floor]
    specialist: dict[str, int] = {}
    for s in index.stories:   # quota already used in this window by earlier runs
        if (s.get("_frozen") and s.get("category") in SPECIALIST_CATEGORIES
                and s.get("importance", 0) < floor and s["date"] >= iso(since)):
            specialist[s["category"]] = specialist.get(s["category"], 0) + 1
    used_before = sum(specialist.values())

    def specialist_source(s: dict) -> bool:
        sig = s["signals"]
        weights = [int(fmap[f].get("weight", 0)) for f in sig.get("feed_ids") or [] if f in fmap]
        return bool(sig.get("hn_points")) or "anthropic" in (sig.get("feed_ids") or []) \
            or max(weights, default=0) >= SPECIALIST_MIN_FEED_WEIGHT

    for s in sorted(new, key=lambda s: (-s["importance"], s["date"])):
        cat = s["category"]
        if (s["importance"] < floor and s["importance"] >= min(floor, SPECIALIST_FLOOR)
                and cat in SPECIALIST_CATEGORIES and specialist.get(cat, 0) < SPECIALIST_MAX_PER_RUN
                and specialist_source(s)):
            specialist[cat] = specialist.get(cat, 0) + 1
            keep.append(s)
    stats["specialist_kept"] = sum(specialist.values()) - used_before
    stats["below_floor"] = len(new) - len(keep)
    keep.sort(key=lambda s: (-s["importance"], s["date"]))
    if limit is not None:
        keep = keep[:limit]

    changed = []
    for s in index.changed_existing():
        stories.refresh_existing(s, fmap)
        changed.append(s)

    stats["new_written"] = len(keep)
    stats["existing_updated"] = len(changed)
    if dry_run:
        stats["preview"] = [{"importance": s["importance"], "category": s["category"], "title": s["title"],
                             "url": s["sources"][0]["url"], "sources": len(s["sources"]),
                             "image": bool(s["image"])} for s in keep]
    else:
        for s in sorted(keep, key=lambda s: (s["date"], s["id"])):
            stories.save(s, index)
        for s in changed:
            if s.get("_dirty"):
                stories.save(s)
        enrich.compact_cache()
    stats["seconds"] = round(time.time() - t0, 1)
    return stats


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--since-hours", type=float, default=14)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--limit", type=int, default=None, help="max new stories to write (top by importance)")
    ap.add_argument("--floor", type=int, default=DEFAULT_FLOOR, help="importance floor for new stories")
    ap.add_argument("--hn-min-points", type=int, default=40)
    ap.add_argument("--no-terms", action="store_true", help="HN: sweep only, skip keyword queries")
    ap.add_argument("--skip-hn", action="store_true")
    ap.add_argument("--skip-feeds", action="store_true")
    ap.add_argument("--pretty", action="store_true", help="indent the JSON (dry-run previews)")
    args = ap.parse_args(argv)
    stats = run(args.since_hours, args.dry_run, args.limit, args.floor, args.hn_min_points,
                not args.no_terms, args.skip_hn, args.skip_feeds)
    print(json.dumps(stats, ensure_ascii=False, indent=2 if args.pretty else None))
    return 0


if __name__ == "__main__":
    sys.exit(main())
