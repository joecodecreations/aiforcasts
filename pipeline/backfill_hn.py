"""One-off historical backfill from Hacker News (origin "hn").

python -m pipeline.backfill_hn --start 2025-12-11 --end 2026-12-11 [--min-points 100] [--workers 4]
                               [--min-per-day 6] [--max-per-day 15] [--floor-points 60] [--dry-run]

Day by day (UTC): every HN story with points >= --floor-points -> relevance filter (title, URL,
domain; weak title hints get the page description checked) -> keep stories with points >=
--min-points, topped up to --min-per-day from the next best ones (>= --floor-points), capped at
--max-per-day -> cluster against disk -> enrich -> classify -> importance -> write.

Resumable: finished days are recorded in data/cache/backfill_hn_progress.json and skipped on the
next run (--redo ignores it). Progress lines go to stdout and data/cache/backfill_hn.log.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import sys
import time
from datetime import date, datetime, timedelta, timezone

from . import cluster, enrich, feeds, hn, relevance, stories
from .common import DATA, load_stories, url_key

PROGRESS = DATA / "cache" / "backfill_hn_progress.json"
LOG = DATA / "cache" / "backfill_hn.log"


def log(msg: str) -> None:
    line = f"{datetime.now(timezone.utc):%Y-%m-%dT%H:%M:%SZ} {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def load_progress() -> dict:
    if PROGRESS.exists():
        return json.loads(PROGRESS.read_text())
    return {"done": {}}


def save_progress(p: dict) -> None:
    PROGRESS.parent.mkdir(parents=True, exist_ok=True)
    tmp = PROGRESS.with_suffix(".tmp")
    tmp.write_text(json.dumps(p, indent=1, sort_keys=True))
    tmp.replace(PROGRESS)


def fetch_day(day: date, floor_points: int) -> list[dict]:
    start = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
    return hn.collect(start, start + timedelta(days=1), floor_points, use_terms=False)


def select_day(cands: list[dict], min_points: int, floor_points: int, min_per_day: int,
               max_per_day: int) -> tuple[list[dict], dict]:
    yes, maybe = [], []
    for c in cands:
        v = relevance.check(c["title"], c["description"], c["url"])
        if v.result == "yes":
            yes.append(c)
        elif v.result == "maybe" and c["hn_points"] >= min_points:
            maybe.append(c)
    if maybe:
        entries = enrich.enrich_many([c["url"] for c in maybe])
        for c in maybe:
            e = entries.get(url_key(c["url"])) or {}
            if relevance.check(c["title"], e.get("description") or "", c["url"]).result == "yes":
                c["description"] = c["description"] or e.get("description") or ""
                yes.append(c)
    yes.sort(key=lambda c: (-c["hn_points"], c["date"]))
    chosen = [c for c in yes if c["hn_points"] >= min_points]
    if len(chosen) < min_per_day:
        extra = [c for c in yes if floor_points <= c["hn_points"] < min_points]
        chosen += extra[: min_per_day - len(chosen)]
    chosen = chosen[:max_per_day]
    return chosen, {"stories": len(cands), "relevant": len(yes), "maybe": len(maybe), "chosen": len(chosen)}


def run(start: date, end: date, min_points: int = 100, workers: int = 4, min_per_day: int = 6,
        max_per_day: int = 15, floor_points: int = 60, chunk_days: int = 7, dry_run: bool = False,
        redo: bool = False) -> dict:
    t0 = time.time()
    progress = load_progress()
    done = progress.setdefault("done", {})
    days = []
    d = start
    while d < end:
        if redo or dry_run or d.isoformat() not in done:
            days.append(d)
        d += timedelta(days=1)
    log(f"backfill {start}..{end}: {len(days)} days to do (min_points={min_points}, "
        f"per_day={min_per_day}-{max_per_day}, floor_points={floor_points}, dry_run={dry_run})")
    fmap = feeds.feeds_by_id()
    index = cluster.Index(load_stories())
    totals = {"days": 0, "new": 0, "merged": 0, "with_image": 0, "hn_stories": 0, "relevant": 0}
    preview = []
    for i in range(0, len(days), chunk_days):
        chunk = days[i: i + chunk_days]
        with cf.ThreadPoolExecutor(workers) as ex:
            fetched = list(ex.map(lambda dd: fetch_day(dd, floor_points), chunk))
        chosen_all, per_day = [], {}
        for dd, cands in zip(chunk, fetched):
            chosen, st = select_day(cands, min_points, floor_points, min_per_day, max_per_day)
            per_day[dd.isoformat()] = st
            totals["hn_stories"] += st["stories"]
            totals["relevant"] += st["relevant"]
            chosen_all.extend(chosen)
        chosen_all.sort(key=lambda c: (c["date"], -cluster.candidate_rank(c), c["url"]))
        new_before = {id(s) for s in index.new_stories()}
        merged = 0
        for c in chosen_all:
            _, created = index.add(c)
            merged += not created
        new = [s for s in index.new_stories() if id(s) not in new_before]
        entries = stories.primary_entries(new)
        generic = enrich.generic_images()
        for s in new:
            stories.finalize_new(s, entries, generic, fmap)
        changed = index.changed_existing()
        for s in changed:
            stories.refresh_existing(s, fmap)
        if not dry_run:
            for s in sorted(new, key=lambda s: (s["date"], s["id"])):
                stories.save(s, index)
                s["_frozen"] = True          # on disk now: later merges must not move it
            for s in changed:
                stories.save(s)
                s["_dirty"] = False
            for dd in chunk:
                done[dd.isoformat()] = per_day[dd.isoformat()] | {
                    "written": sum(1 for s in new if s["date"][:10] == dd.isoformat())}
            save_progress(progress)
        else:
            for s in new:
                s["_frozen"] = True
                preview.append(s)
        totals["days"] += len(chunk)
        totals["new"] += len(new)
        totals["merged"] += merged
        totals["with_image"] += sum(1 for s in new if s.get("image"))
        log(f"{chunk[0]}..{chunk[-1]}: new={len(new)} merged={merged} updated={len(changed)} "
            f"(total new={totals['new']}, {totals['new'] / max(1, totals['days']):.1f}/day, "
            f"{time.time() - t0:.0f}s)")
    if not dry_run:
        removed = enrich.fix_story_images()
        enrich.compact_cache()
        totals["generic_images_removed"] = removed
    totals["seconds"] = round(time.time() - t0, 1)
    if dry_run:
        totals["preview"] = [{"date": s["date"], "importance": s["importance"], "category": s["category"],
                              "points": s["signals"].get("hn_points"), "title": s["title"],
                              "url": s["sources"][0]["url"], "sources": len(s["sources"]),
                              "image": bool(s["image"]), "tags": s["tags"]} for s in preview]
    log("done: " + json.dumps({k: v for k, v in totals.items() if k != "preview"}))
    return totals


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--start", required=True, help="first day, YYYY-MM-DD (UTC)")
    ap.add_argument("--end", required=True, help="end day, exclusive, YYYY-MM-DD")
    ap.add_argument("--min-points", type=int, default=100)
    ap.add_argument("--floor-points", type=int, default=60)
    ap.add_argument("--min-per-day", type=int, default=6)
    ap.add_argument("--max-per-day", type=int, default=15)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--chunk-days", type=int, default=7)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--redo", action="store_true", help="ignore the progress file")
    ap.add_argument("--preview-out", help="dry run: write the preview JSON here")
    args = ap.parse_args(argv)
    totals = run(date.fromisoformat(args.start), date.fromisoformat(args.end), args.min_points,
                 args.workers, args.min_per_day, args.max_per_day, args.floor_points, args.chunk_days,
                 args.dry_run, args.redo)
    if args.preview_out and "preview" in totals:
        with open(args.preview_out, "w") as f:
            json.dump(totals["preview"], f, indent=1, ensure_ascii=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
