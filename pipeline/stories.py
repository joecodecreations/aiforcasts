"""Turn clustered stories into final story files (shared by ingest, backfill_hn and research imports).

Writing is merge-safe: the AI layer may have written a story file after we loaded it, so save()
re-reads the file and only replaces the fields the deterministic pipeline owns.
"""
from __future__ import annotations

import json

from . import classify, cluster, enrich, importance
from .common import ROOT, iso, load_stories, now_utc, story_path, url_key, write_story

INTERNAL_KEYS = ("_frozen", "_dirty", "_ranks", "_images", "_path")
# Fields the deterministic pipeline may change on a story that already exists on disk.
PIPELINE_FIELDS = ("sources", "signals", "importance")


def primary_entries(stories: list[dict], progress=None) -> dict[str, dict]:
    """Enrich the primary URL of each story (cached)."""
    return enrich.enrich_many([s["sources"][0]["url"] for s in stories], progress=progress)


def finalize_new(s: dict, entries: dict[str, dict], generic: set[str], feeds: dict[str, dict]) -> dict:
    """Fill publisher, image, description, category, tags, importance for a story not yet on disk."""
    primary = s["sources"][0]
    s["id"] = "s-" + url_key(primary["url"])
    entry = entries.get(url_key(primary["url"]))
    for src in s["sources"]:
        e = entries.get(url_key(src["url"])) if src is primary else None
        src["publisher"] = enrich.publisher_from(e, src["url"]) if e else (src.get("publisher") or enrich.publisher_from(None, src["url"]))
    sig = s["signals"]
    if entry and entry.get("description"):
        # The publisher's own summary beats a feed excerpt or HN text; those stay as the fallback.
        sig["description"] = entry["description"]
    if not s["sources"][0].get("date") and entry and entry.get("published"):
        s["sources"][0]["date"] = entry["published"]
    fallback = None
    for img in s.get("_images") or []:
        if img and img.get("url"):
            fallback = img["url"]
            break
    s["image"] = enrich.image_for(entry, primary["publisher"], generic, fallback=fallback, alt=s["title"])
    s["category"], s["tags"] = classify.classify_story(s, feeds)
    s["importance"] = importance.score(s, feeds)
    return s


def refresh_existing(s: dict, feeds: dict[str, dict]) -> dict:
    """An on-disk story got a new source or new HN numbers: recompute importance only.
    Title, category, tags and AI fields are left alone (the AI layer may own them)."""
    s["importance"] = importance.score(s, feeds)
    return s


def _strip(d: dict) -> dict:
    return {k: v for k, v in d.items() if k not in INTERNAL_KEYS and k != "updated"}


def save(s: dict, index=None) -> str | None:
    """Write a story. If its file already exists, merge with what's on disk instead of clobbering it:
    only PIPELINE_FIELDS (+ an image if it had none) are replaced; title, category, tags and the AI
    fields on disk always win. Returns the path, or None when nothing changed."""
    if index is not None:
        index.assign_slug(s)
    clean = {k: v for k, v in s.items() if k not in INTERNAL_KEYS}
    path = story_path(clean)
    if path.exists():
        try:
            disk = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            disk = None
        if disk is not None:
            merged = dict(disk)
            for k in PIPELINE_FIELDS:
                merged[k] = clean.get(k)
            if not disk.get("image") and clean.get("image"):
                merged["image"] = clean["image"]
            if _strip(merged) == _strip(disk):
                return None
            clean = merged
    clean["updated"] = iso(now_utc())
    return str(write_story(clean))


def update_file(rel_or_abs_path: str, fn) -> bool:
    """Read-modify-write one story file right away (keeps the race window with the AI layer tiny).
    fn(story) mutates the dict and returns True if it changed anything."""
    from pathlib import Path
    p = Path(rel_or_abs_path)
    if not p.is_absolute():
        p = ROOT / p
    try:
        story = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    if not fn(story):
        return False
    write_story(story)
    return True


# ---------------------------------------------------------------- helpers for other importers

def enrich_story(story: dict, refresh: bool = False) -> dict:
    """Enrich one story dict in place (primary source URL): publisher, image (if missing),
    description (if missing), primary source date (if missing). Does not write the file."""
    if not story.get("sources"):
        return story
    primary = story["sources"][0]
    entry = enrich.enrich_many([primary["url"]], refresh=refresh).get(url_key(primary["url"]))
    if not entry:
        return story
    primary["publisher"] = enrich.publisher_from(entry, primary["url"])
    sig = story.setdefault("signals", {})
    if not sig.get("description") and entry.get("description"):
        sig["description"] = entry["description"]
    if not primary.get("date") and entry.get("published"):
        primary["date"] = entry["published"]
    if not story.get("image"):
        story["image"] = enrich.image_for(entry, primary["publisher"], enrich.generic_images(),
                                          alt=story.get("title") or "")
    return story


def add_candidates(cands: list[dict], feeds: dict[str, dict] | None = None, dry_run: bool = False,
                   index: "cluster.Index | None" = None) -> dict:
    """Import already-relevant candidates (e.g. from an agent research pass) the same way ingest does:
    cluster against disk -> enrich new stories -> classify -> importance -> write.
    Each candidate needs url, title, date (datetime or ISO string); publisher/description/origin optional
    (origin defaults to "agent"). No relevance filter and no importance floor: the caller decided.
    Returns {"new": [...paths], "merged": n, "updated": [...paths]}."""
    from .feeds import feeds_by_id
    feeds = feeds if feeds is not None else feeds_by_id()
    index = index or cluster.Index(load_stories())
    norm = [cluster.as_candidate(c, default_origin="agent") for c in cands]
    norm.sort(key=lambda c: (c["date"], -cluster.candidate_rank(c), c["url"]))
    before = {id(s) for s in index.new_stories()}
    merged = 0
    for c in norm:
        _, created = index.add(c)
        merged += not created
    new = [s for s in index.new_stories() if id(s) not in before]
    entries = primary_entries(new)
    generic = enrich.generic_images()
    for s in new:
        finalize_new(s, entries, generic, feeds)
    changed = index.changed_existing()
    for s in changed:
        refresh_existing(s, feeds)
    out = {"new": [], "merged": merged, "updated": []}
    if dry_run:
        out["new"] = [{"title": s["title"], "category": s["category"], "url": s["sources"][0]["url"]} for s in new]
        return out
    for s in sorted(new, key=lambda s: (s["date"], s["id"])):
        p = save(s, index)
        s["_frozen"] = True
        if p:
            out["new"].append(p)
    for s in changed:
        p = save(s)
        s["_dirty"] = False
        if p:
            out["updated"].append(p)
    return out
