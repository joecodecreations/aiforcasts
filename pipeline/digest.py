"""Daily and monthly briefings.

    python -m pipeline.digest --day YYYY-MM-DD      # one day
    python -m pipeline.digest --month YYYY-MM       # one month
    python -m pipeline.digest --backfill            # every day/month with stories whose digest
                                                    # is missing or out of date
    options: --provider X  --workers N  --spread  --force  --upgrade-fallbacks  --dry-run
             --since YYYY-MM-DD (backfill only)

The story picks are deterministic: `top` and `by_category` (days) and `top` (months) come
from `importance`. The AI only writes `title` + `intro` (and, for months, groups the top
stories into 3-5 `themes` whose ids are checked against the input). A digest is rewritten
only when its story picks changed (or with --force, or --upgrade-fallbacks when it was made
without AI), so reruns cost no AI calls. If the AI is unavailable or fails validation twice,
a deterministic title/intro/themes is written instead (`ai: null`).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

from . import ai
from .common import DIGESTS, ROOT, categories, category_slugs
from .summarize import copy_sources, description_of, iter_stories, strip_publisher_suffix

VERSION = "dig-v1"
PROMPTS = ROOT / "prompts"
DAY_TOP = 5
MONTH_TOP = 10
MONTH_AI_INPUT = 40
DAY_DIR = DIGESTS / "days"
MONTH_DIR = DIGESTS / "months"

TITLE_MAX = 90
DAY_INTRO_WORDS = (30, 100)       # prompt asks 35-90
DAY_INTRO_SENTENCES = (1, 4)      # prompt asks 2-3
MONTH_INTRO_WORDS = (105, 200)    # prompt asks 120-180
THEME_IDS = (2, 8)


# ---------------------------------------------------------------- helpers


def score(s: dict) -> float:
    imp = s.get("importance")
    if isinstance(imp, dict):
        imp = imp.get("score")
    try:
        return float(imp or 0)
    except (TypeError, ValueError):
        return 0.0


def ranked(stories: list[dict]) -> list[dict]:
    return sorted(stories, key=lambda s: (-score(s), -len(s.get("sources") or []), s["date"], s["id"]))


def title_of(s: dict) -> str:
    return strip_publisher_suffix(ai.norm_ws(s.get("title") or ""), s).rstrip(".")


def text_of(s: dict) -> str:
    return s.get("summary") or ai.truncate_sentences(description_of(s), 60) or ""


def fmt_day(day: str) -> str:
    d = datetime.fromisoformat(day)
    return f"{d:%B} {d.day}, {d.year}"


def fmt_month(month: str) -> str:
    d = datetime.fromisoformat(month + "-01")
    return f"{d:%B %Y}"


def write_json(path: Path, obj: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def read_json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def allowed_for(stories: list[dict], date_str: str) -> set[float]:
    texts = []
    for s in stories:
        texts += [s.get("title") or "", text_of(s)] + copy_sources(s)
    return ai.allowed_numbers(texts, ai.date_numbers(date_str))


def copy_for(stories: list[dict]) -> list[str]:
    out = []
    for s in stories:
        out += copy_sources(s)
    return out


def check_title(title, allowed) -> list[str]:
    if not isinstance(title, str) or not title.strip():
        return ["title is empty"]
    title = ai.norm_ws(title)
    r = []
    if len(title) > TITLE_MAX:
        r.append(f"title is {len(title)} characters (max {TITLE_MAX})")
    if ai.is_clickbait(title):
        r.append("title reads as clickbait")
    r += [f"title {x}" for x in ai.prose_problems(title, allowed=allowed, copy_sources=[])]
    return r


def check_intro(intro, allowed, copy_src, words: tuple[int, int], sents: tuple[int, int] | None,
                want: str) -> list[str]:
    if not isinstance(intro, str) or not intro.strip():
        return ["intro is empty"]
    intro = ai.norm_ws(intro)
    r = []
    n = ai.word_count(intro)
    if not words[0] <= n <= words[1]:
        r.append(f"intro is {n} words (want {want})")
    if sents:
        ns = len(ai.sentences(intro))
        if not sents[0] <= ns <= sents[1]:
            r.append(f"intro has {ns} sentences (want 2-3)")
    r += [f"intro {x}" for x in ai.prose_problems(intro, allowed=allowed, copy_sources=copy_src)]
    return r


def ask(chain: ai.Chain, prompt_file: str, payload: dict, schema: dict, validate,
        start: int = 0) -> tuple[dict | None, ai.Provider | None, list[str]]:
    """Call the chain, validate, retry once with the reasons, return (fields, provider, reasons)."""
    system = (PROMPTS / prompt_file).read_text(encoding="utf-8")
    reasons: list[str] = []
    for attempt in (1, 2):
        user = "Input:\n" + json.dumps(payload, ensure_ascii=False, indent=1)
        sys_text = system
        if reasons:
            sys_text += ("\n\n# Second attempt\nYour previous answer was rejected by our automatic checks: "
                         + "; ".join(reasons) + ". Write it again from scratch and fix that. "
                         "Use only numbers from the input and respect every length limit.")
        try:
            out, provider = chain.complete_json(sys_text, user, schema, start=start)
        except ai.AIError as e:
            reasons = [f"provider error: {e}"]
            continue
        fields, reasons = validate(out)
        if fields is not None:
            return fields, provider, []
    return None, None, reasons


# ---------------------------------------------------------------- daily


def day_picks(stories: list[dict]) -> tuple[list[str], dict[str, list[str]]]:
    r = ranked(stories)
    top = [s["id"] for s in r[:DAY_TOP]]
    by_cat: dict[str, list[str]] = {}
    for slug in category_slugs():
        ids = [s["id"] for s in r if s.get("category") == slug]
        if ids:
            by_cat[slug] = ids
    other = [s["id"] for s in r if s.get("category") not in by_cat and s.get("category") not in category_slugs()]
    if other:
        by_cat.setdefault("companies", []).extend(other)  # the site files unknown categories here too
    return top, by_cat


DAY_SCHEMA = {"type": "object", "properties": {"title": {"type": "string"}, "intro": {"type": "string"}},
              "required": ["title", "intro"], "additionalProperties": False}


def day_fallback(day: str, top_stories: list[dict], n_total: int, n_cats: int) -> dict:
    lead = title_of(top_stories[0]) if top_stories else ""
    title = f"AI news, {fmt_day(day)}" + (f": {lead}" if lead else "")
    if len(title) > 140:
        title = title[:139].rsplit(" ", 1)[0] + "…"
    parts = []
    if top_stories:
        parts.append(f"The day's top story: {title_of(top_stories[0])}.")
    if len(top_stories) > 1:
        parts.append("Also notable: " + "; ".join(title_of(s) for s in top_stories[1:3]) + ".")
    parts.append(f"AIForcasts tracked {n_total} {'story' if n_total == 1 else 'stories'} "
                 f"across {n_cats} {'category' if n_cats == 1 else 'categories'}.")
    return {"title": title, "intro": " ".join(parts)}


def build_day(day: str, stories: list[dict], chain: ai.Chain, force=False, upgrade=False,
              dry_run=False, start: int = 0) -> str:
    path = DAY_DIR / f"{day}.json"
    top, by_cat = day_picks(stories)
    old = read_json(path)
    if old and not force and old.get("top") == top and old.get("by_category") == by_cat \
            and not (upgrade and old.get("ai") is None and chain.has_ai):
        return "unchanged"
    by_id = {s["id"]: s for s in stories}
    top_stories = [by_id[i] for i in top]
    allowed = allowed_for(top_stories, day) | {float(len(stories)), float(len(by_cat))}
    copy_src = copy_for(top_stories)

    def validate(out):
        reasons = check_title(out.get("title"), allowed) + \
            check_intro(out.get("intro"), allowed, copy_src, DAY_INTRO_WORDS, DAY_INTRO_SENTENCES, "35-90")
        if reasons:
            return None, reasons
        return {"title": ai.norm_ws(out["title"]), "intro": ai.norm_ws(out["intro"])}, []

    fields, provider, reasons = (None, None, [])
    if chain.has_ai and top_stories:
        payload = {"stories": [{"headline": title_of(s), "category": s.get("category"),
                                "summary": text_of(s)} for s in top_stories],
                   "stories_tracked_today": len(stories)}
        fields, provider, reasons = ask(chain, "digest_day.md", payload, DAY_SCHEMA, validate, start)
    if fields is None:
        fields = day_fallback(day, top_stories, len(stories), len(by_cat))
        ai_info = None
    else:
        ai_info = {**provider.info(), "at": ai.now_iso(), "version": VERSION}
    obj = {"date": day, "title": fields["title"], "intro": fields["intro"], "top": top,
           "by_category": by_cat, "ai": ai_info, "updated": ai.now_iso()}
    if dry_run:
        print(json.dumps(obj, ensure_ascii=False, indent=1))
    else:
        write_json(path, obj)
    tag = provider.name if provider else "fallback"
    return f"{tag}" + (f" (rejected: {reasons[0]})" if reasons else "")


# ---------------------------------------------------------------- monthly


def month_schema() -> dict:
    theme = {"type": "object",
             "properties": {"name": {"type": "string"}, "story_ids": {"type": "array", "items": {"type": "string"}}},
             "required": ["name", "story_ids"], "additionalProperties": False}
    return {"type": "object",
            "properties": {"title": {"type": "string"}, "intro": {"type": "string"},
                           "themes": {"type": "array", "items": theme}},
            "required": ["title", "intro", "themes"], "additionalProperties": False}


def clean_themes(themes, valid_ids: list[str]) -> tuple[list[dict], list[str]]:
    """Keep only ids from the input, each id in one theme; drop themes left with < 2 ids."""
    valid = set(valid_ids)
    seen: set[str] = set()
    out, notes = [], []
    for t in themes if isinstance(themes, list) else []:
        if not isinstance(t, dict):
            continue
        name = ai.norm_ws(t.get("name") if isinstance(t.get("name"), str) else "")
        if not name or len(name) > 60 or ai.has_url(name) or ai.has_markdown(name) or ai.hype_word(name):
            notes.append(f"theme name rejected: {name[:40]!r}")
            continue
        ids = []
        for i in t.get("story_ids") or []:
            if isinstance(i, str) and i in valid and i not in seen:
                ids.append(i)
                seen.add(i)
            elif isinstance(i, str) and i not in valid:
                notes.append("unknown story id dropped")
        ids = ids[:THEME_IDS[1]]
        if len(ids) >= THEME_IDS[0]:
            out.append({"name": name, "story_ids": ids})
        else:
            notes.append(f"theme {name[:30]!r} had < {THEME_IDS[0]} valid ids")
    return out[:5], notes


def month_fallback(month: str, stories: list[dict]) -> dict:
    r = ranked(stories)
    names = {c["slug"]: c["name"] for c in categories()}
    groups: dict[str, list[dict]] = defaultdict(list)
    for s in r:
        groups[s.get("category") if s.get("category") in names else "companies"].append(s)
    order = sorted(groups, key=lambda c: (-sum(score(s) for s in groups[c][:10]), c))
    themes = [{"name": names[c], "story_ids": [s["id"] for s in groups[c][:6]]} for c in order[:5]]
    busiest = [f"{names[c]} ({len(groups[c])})" for c in sorted(groups, key=lambda c: -len(groups[c]))[:3]]
    n = len(stories)
    parts = [f"In {fmt_month(month)}, AIForcasts tracked {n} {'story' if n == 1 else 'stories'} about artificial intelligence."]
    if busiest:
        parts.append("The busiest areas were " + (", ".join(busiest[:-1]) + " and " + busiest[-1]
                                                  if len(busiest) > 1 else busiest[0]) + ".")
    if r:
        parts.append("The month's top stories: " + "; ".join(title_of(s) for s in r[:4]) + ".")
    lead = title_of(r[0]) if r else ""
    title = f"AI news in {fmt_month(month)}" + (f": {lead}" if lead else "")
    if len(title) > 140:
        title = title[:139].rsplit(" ", 1)[0] + "…"
    return {"title": title, "intro": " ".join(parts), "themes": themes}


def build_month(month: str, stories: list[dict], chain: ai.Chain, force=False, upgrade=False,
                dry_run=False, start: int = 0) -> str:
    path = MONTH_DIR / f"{month}.json"
    r = ranked(stories)
    top = [s["id"] for s in r[:MONTH_TOP]]
    old = read_json(path)
    if old and not force and old.get("top") == top \
            and not (upgrade and old.get("ai") is None and chain.has_ai):
        return "unchanged"
    pool = r[:MONTH_AI_INPUT]
    pool_ids = [s["id"] for s in pool]
    allowed = allowed_for(pool, month + "-01") | {float(len(stories))}
    copy_src = copy_for(pool)
    min_themes = 3 if len(pool) >= 12 else 1

    def validate(out):
        reasons = check_title(out.get("title"), allowed) + \
            check_intro(out.get("intro"), allowed, copy_src, MONTH_INTRO_WORDS, None, "120-180")
        themes, notes = clean_themes(out.get("themes"), pool_ids)
        if len(themes) < min_themes:
            reasons.append(f"only {len(themes)} usable themes (want 3-5, each with 2-8 input ids)"
                           + (f"; {notes[0]}" if notes else ""))
        if reasons:
            return None, reasons
        return {"title": ai.norm_ws(out["title"]), "intro": ai.norm_ws(out["intro"]), "themes": themes}, []

    fields, provider, reasons = (None, None, [])
    if chain.has_ai and pool:
        payload = {"month": fmt_month(month), "stories_tracked": len(stories),
                   "stories": [{"id": s["id"], "headline": title_of(s), "category": s.get("category"),
                                "summary": ai.truncate_sentences(text_of(s), 60)} for s in pool]}
        fields, provider, reasons = ask(chain, "digest_month.md", payload, month_schema(), validate, start)
    if fields is None:
        fields = month_fallback(month, stories)
        ai_info = None
    else:
        ai_info = {**provider.info(), "at": ai.now_iso(), "version": VERSION}
    obj = {"month": month, "title": fields["title"], "intro": fields["intro"], "themes": fields["themes"],
           "top": top, "ai": ai_info, "updated": ai.now_iso()}
    if dry_run:
        print(json.dumps(obj, ensure_ascii=False, indent=1))
    else:
        write_json(path, obj)
    tag = provider.name if provider else "fallback"
    return f"{tag}" + (f" (rejected: {reasons[0]})" if reasons else "")


# ---------------------------------------------------------------- CLI


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Build daily/monthly digests.")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--day", help="YYYY-MM-DD")
    g.add_argument("--month", help="YYYY-MM")
    g.add_argument("--backfill", action="store_true", help="all days and months that need a digest")
    ap.add_argument("--since", help="with --backfill: only days/months from this date on")
    ap.add_argument("--provider")
    ap.add_argument("--workers", type=int, default=1)
    ap.add_argument("--spread", action="store_true",
                    help="rotate jobs across all usable providers (each still falls back to the others)")
    ap.add_argument("--force", action="store_true", help="rewrite even if the story picks did not change")
    ap.add_argument("--upgrade-fallbacks", action="store_true",
                    help="rewrite digests that were made without AI when an AI provider is available")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)

    if a.day and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", a.day):
        ap.error("--day wants YYYY-MM-DD")
    if a.month and not re.fullmatch(r"\d{4}-\d{2}", a.month):
        ap.error("--month wants YYYY-MM")

    chain = ai.Chain(a.provider)
    stories = iter_stories()
    by_day: dict[str, list[dict]] = defaultdict(list)
    by_month: dict[str, list[dict]] = defaultdict(list)
    for s in stories:
        by_day[s["date"][:10]].append(s)
        by_month[s["date"][:7]].append(s)

    jobs = []
    if a.day:
        jobs.append(("day", a.day))
    elif a.month:
        jobs.append(("month", a.month))
    else:
        since = a.since or ""
        jobs += [("day", d) for d in sorted(by_day, reverse=True) if d >= since]
        jobs += [("month", m) for m in sorted(by_month, reverse=True) if m >= since[:7]]

    def run(job):
        kind, key = job
        start = jobs.index(job) if a.spread else 0
        if kind == "day":
            if not by_day.get(key):
                return job, "no stories"
            return job, build_day(key, by_day[key], chain, a.force, a.upgrade_fallbacks, a.dry_run, start)
        if not by_month.get(key):
            return job, "no stories"
        return job, build_month(key, by_month[key], chain, a.force, a.upgrade_fallbacks, a.dry_run, start)

    t0 = time.time()
    counts: dict[str, int] = defaultdict(int)
    with ThreadPoolExecutor(max_workers=max(1, a.workers)) as ex:
        for f in as_completed([ex.submit(run, j) for j in jobs]):
            try:
                (kind, key), res = f.result()
            except Exception as e:  # keep going; one bad day must not stop the backfill
                print(f"[digest] crashed: {e!r}", file=sys.stderr)
                counts["crashed"] += 1
                continue
            counts[res.split(" ")[0]] += 1
            if res != "unchanged" or not a.backfill:
                print(f"[digest] {kind} {key}: {res}", file=sys.stderr, flush=True)
    print(f"[digest] {len(jobs)} jobs in {time.time() - t0:.0f}s: "
          + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())), file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
