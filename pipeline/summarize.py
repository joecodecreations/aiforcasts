"""Write the AI layer of each story: summary, key points, why it matters, title, category, tags.

    python -m pipeline.summarize [--provider X] [--batch 8] [--workers N] [--since YYYY-MM-DD]
                                 [--until YYYY-MM-DD] [--limit N] [--redo] [--upgrade-fallbacks]
                                 [--spread] [--dry-run] [--log rejections.jsonl]

Picks stories whose `summary` is null (or whose `ai.version` is not the current one), newest
first, sends them to the provider chain in batches (JSON in, strict JSON out, one entry per
story id), validates every field in code, retries rejected stories once with a stricter
instruction, and falls back to the deterministic summary (cleaned feed description) if they
fail again. Only the AI fields are ever written: id, slug, date, sources, image, signals,
importance and origin are never touched, so URLs never change.

Safe to run while the collector is writing: files younger than 60 s or that do not parse are
skipped, every write re-reads the file first and swaps it in atomically.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from . import ai
from .common import ROOT, STORIES, STORY_KEYS, categories, category_slugs, domain_of, story_path

VERSION = "summ-v1"
PROMPTS = ROOT / "prompts"
MIN_AGE_S = 60  # leave files the collector touched in the last minute alone

# Validator limits. The prompt asks for 45-90 words / 18 / 35; the slack here keeps a
# near miss from costing a retry.
SUMMARY_WORDS = (35, 100)
SUMMARY_WORDS_THIN = (14, 75)
SUMMARY_SENTENCES = (2, 4)
SUMMARY_SENTENCES_THIN = (1, 3)
KEY_POINT_MAX_WORDS = 20
KEY_POINTS = (2, 4)
KEY_POINTS_THIN = (1, 4)
WHY_MAX_WORDS = 40
OUTLOOK_WHY_MAX_WORDS = 24  # prompt asks <= 20
TITLE_MAX = 90
MAX_TAGS = 6
THIN_DESCRIPTION_WORDS = 45  # most og:descriptions are 15-35 words: too little for 45-90

_write_lock = threading.Lock()


# ---------------------------------------------------------------- story files


def read_story(path: Path) -> dict | None:
    """A story dict with _path/_mtime, or None if the file is too fresh, missing or invalid."""
    try:
        st = path.stat()
        if time.time() - st.st_mtime < MIN_AGE_S:
            return None
        s = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(s, dict) or not all(s.get(k) for k in ("id", "slug", "date", "title")):
        return None
    s["_path"] = path
    s["_mtime"] = st.st_mtime
    return s


def iter_stories(since: str | None = None, until: str | None = None) -> list[dict]:
    """All readable stories in the date range, newest first (tolerant, unlike load_stories)."""
    out = []
    for p in STORIES.rglob("*.json"):
        day = p.name[:10]
        if since and day < since:
            continue
        if until and day > until:
            continue
        s = read_story(p)
        if s and (not since or s["date"][:10] >= since) and (not until or s["date"][:10] <= until):
            out.append(s)
    out.sort(key=lambda s: (s["date"], s["id"]), reverse=True)
    return out


def serialize(story: dict) -> str:
    """Byte-for-byte the same format as common.write_story()."""
    clean = {k: story.get(k) for k in STORY_KEYS}
    return json.dumps(clean, ensure_ascii=False, indent=2) + "\n"


def atomic_write_story(story: dict) -> Path:
    """common.write_story() semantics, but written to a temp file and renamed into place so a
    reader (the collector, the site build) never sees a half-written file."""
    path = story_path(story)
    text = serialize(story)
    if path.exists() and path.read_text(encoding="utf-8") == text:
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
    return path


AI_FIELDS = ("title", "category", "tags", "summary", "key_points", "why_it_matters", "outlook", "ai",
             "updated")


def commit(story: dict, fields: dict, require_pending: bool = True) -> str:
    """Merge `fields` into the current on-disk copy of `story` and write it atomically.

    Returns "written", "unchanged", or a skip reason. Re-reads the file under a lock so
    a collector update since we loaded it is kept (only AI_FIELDS come from us).
    """
    path: Path = story["_path"]
    with _write_lock:
        try:
            current = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return "skipped: file vanished or unreadable"
        if current.get("id") != story["id"]:
            return "skipped: file now holds another story"
        if require_pending and (current.get("ai") or {}).get("version") == VERSION \
                and current.get("summary"):
            return "skipped: already summarized by another run"
        for k in AI_FIELDS:
            if k in fields:
                current[k] = fields[k]
        if story_path(current) != path:  # date/slug must never move
            return "skipped: path would change"
        before = path.read_text(encoding="utf-8")
        if serialize(current) == before:
            return "unchanged"
        atomic_write_story(current)
        return "written"


# ---------------------------------------------------------------- inputs


def description_of(story: dict) -> str:
    return ai.clean_text(((story.get("signals") or {}).get("description")) or "")


def source_items(story: dict, limit: int = 5) -> list[dict]:
    out = []
    for src in (story.get("sources") or [])[:limit]:
        if not isinstance(src, dict):
            continue
        pub = src.get("publisher") or src.get("name") or (domain_of(src["url"]) if src.get("url") else "")
        out.append({"publisher": pub, "headline": ai.norm_ws(src.get("title") or "")})
    return out


def is_thin(story: dict) -> bool:
    return ai.word_count(description_of(story)) < THIN_DESCRIPTION_WORDS


def story_input(story: dict) -> dict:
    desc = description_of(story)
    if ai.word_count(desc) > 160:
        desc = ai.truncate_sentences(desc, 160)
    return {
        "id": story["id"],
        "date": story["date"][:10],
        "headline": ai.norm_ws(story["title"]),
        "description": desc,
        "coverage": source_items(story),
        "current_category": story.get("category"),
    }


def copy_sources(story: dict) -> list[str]:
    srcs = [description_of(story), story.get("title") or ""]
    srcs += [s.get("title") or "" for s in (story.get("sources") or []) if isinstance(s, dict)]
    return [s for s in srcs if s]


def input_texts(story: dict) -> list[str]:
    return copy_sources(story) + [p["publisher"] for p in source_items(story, 20)]


def system_prompt() -> str:
    cats = "\n".join(f"- {c['slug']}: {c['name']}. {c['description']}" for c in categories())
    return (PROMPTS / "summarize.md").read_text(encoding="utf-8").replace("{{CATEGORIES}}", cats)


def output_schema() -> dict:
    item = {
        "type": "object",
        "properties": {
            "id": {"type": "string"},
            "title": {"type": "string"},
            "summary": {"type": "string"},
            "key_points": {"type": "array", "items": {"type": "string"}},
            "why_it_matters": {"type": "string"},
            "category": {"type": "string", "enum": category_slugs()},
            "tags": {"type": "array", "items": {"type": "string"}},
            "outlook": {
                "type": "object",
                "properties": {
                    "side": {"type": "string", "enum": ["good", "bad"]},
                    "score": {"type": "integer"},
                    "why": {"type": "string"},
                },
                "required": ["side", "score", "why"],
                "additionalProperties": False,
            },
        },
        "required": ["id", "title", "summary", "key_points", "why_it_matters", "category", "tags", "outlook"],
        "additionalProperties": False,
    }
    return {"type": "object", "properties": {"stories": {"type": "array", "items": item}},
            "required": ["stories"], "additionalProperties": False}


# ---------------------------------------------------------------- validation


def _publishers(story: dict) -> list[str]:
    pubs = {p["publisher"].lower() for p in source_items(story, 20) if p["publisher"]}
    for src in story.get("sources") or []:
        if isinstance(src, dict) and src.get("url"):
            d = domain_of(src["url"]).lower()
            pubs |= {d, d.split(".")[0]}
    return [p for p in pubs if p]


def strip_publisher_suffix(title: str, story: dict) -> str:
    m = re.match(r"^(.*\S)\s+[-–—|:·]\s+([^-–—|:·]{2,60})$", title or "")
    if m and m.group(2).strip().lower() in _publishers(story):
        return m.group(1).strip()
    return title


def _named_tokens(texts: list[str]) -> dict[str, str]:
    """Product/model/company spellings to keep exact: tokens with a digit, inner capital,
    or all caps (GPT-5.2, OpenAI, NVIDIA, xAI). casefold -> exact spelling."""
    out: dict[str, str] = {}
    for t in texts:
        letters = [c for c in t or "" if c.isalpha()]
        if letters and sum(c.isupper() for c in letters) / len(letters) > 0.6:
            continue  # an all-caps headline says nothing about how names are spelled
        for tok in re.findall(r"[A-Za-z][\w.+-]*\w|\b[A-Z]{2,}\b", t or ""):
            if re.search(r"\d", tok) or re.search(r"[a-z][A-Z]", tok) or (tok.isupper() and len(tok) >= 2):
                out.setdefault(tok.casefold(), tok)
    return out


def title_problems(title: str, story: dict, allowed: set[float]) -> list[str]:
    reasons = []
    if not title or not title.strip():
        return ["title is empty"]
    if len(title) > TITLE_MAX:
        reasons.append(f"title is {len(title)} characters (max {TITLE_MAX})")
    if strip_publisher_suffix(title, story) != title:
        reasons.append("title ends with the publisher name")
    if ai.is_clickbait(title) or "!" in title or "?" in title:
        reasons.append("title reads as clickbait")
    letters = [c for c in title if c.isalpha()]
    if letters and sum(c.isupper() for c in letters) / len(letters) > 0.6:
        reasons.append("title is in all caps")
    caps = [w for w in title.split()[1:] if len(w) > 3 and w[0].isalpha()]
    if len(caps) >= 5 and sum(w[0].isupper() for w in caps) / len(caps) > 0.8:
        reasons.append("title is in Title Case, not sentence case")
    if ai.has_url(title) or ai.has_markdown(title):
        reasons.append("title has a URL or Markdown")
    nn = ai.new_numbers(title, allowed)
    if nn:
        reasons.append(f"title has numbers not in the input: {', '.join(nn)}")
    named = _named_tokens(input_texts(story))
    for tok in re.findall(r"[A-Za-z][\w.+-]*\w", title):
        exact = named.get(tok.casefold())
        if exact and exact != tok:
            reasons.append(f"title respells '{exact}' as '{tok}'")
            break
    return reasons


def clean_tags(tags, fallback) -> list[str]:
    out: list[str] = []
    for t in tags if isinstance(tags, list) else []:
        if not isinstance(t, str):
            continue
        t = ai.norm_ws(t.lower().lstrip("#"))
        if not re.fullmatch(r"[a-z0-9][a-z0-9 .+&'’-]{0,38}[a-z0-9+]|[a-z0-9]", t):
            continue
        if t in ("ai", "artificial intelligence", "news", "technology", "tech", "machine learning"):
            continue
        if re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)*\.(com|io|org|net|dev|me|co|app|so|sh|blog|uk|substack)", t):
            continue  # a publisher's domain is not an entity tag
        if t not in out:
            out.append(t)
    if not out:
        out = [t for t in (fallback or []) if isinstance(t, str)]
    return out[:MAX_TAGS]


def check_outlook(raw, allowed: set[float], copy_src: list[str]) -> tuple[dict | None, list[str]]:
    """Good-AI / Bad-AI lean. Contract: {"side": "good"|"bad", "score": -100..100, "why": str, "by": "ai"}.

    The score is clamped and the side is set from its sign (good iff score >= 0), so the two
    never disagree; only a missing/non-numeric score or a bad `why` is a rejection.
    """
    if not isinstance(raw, dict):
        return None, ["outlook is missing"]
    score = raw.get("score")
    if isinstance(score, str) and re.fullmatch(r"[+-]?\d+(\.\d+)?", score.strip()):
        score = float(score)
    if isinstance(score, bool) or not isinstance(score, (int, float)):
        return None, ["outlook score is not a number"]
    score = max(-100, min(100, int(round(score))))
    side = "good" if score >= 0 else "bad"  # the sign wins over whatever `side` the model named
    why = ai.norm_ws(raw.get("why") if isinstance(raw.get("why"), str) else "")
    reasons = []
    if not why:
        reasons.append("outlook why is empty")
    else:
        if ai.word_count(why) > OUTLOOK_WHY_MAX_WORDS:
            reasons.append(f"outlook why is {ai.word_count(why)} words (max 20)")
        reasons += [f"outlook why {r}" for r in ai.prose_problems(why, allowed=allowed, copy_sources=copy_src)]
    if reasons:
        return None, reasons
    return {"side": side, "score": score, "why": why, "by": "ai"}, []


def validate(story: dict, item: dict, salvage: bool = False) -> tuple[dict | None, list[str], list[str]]:
    """Check one model entry against its story.

    Returns (fields, reasons, notes): fields is None when the entry is rejected (reasons say
    why). With salvage=True (the retry attempt) a bad key point is dropped and a bad
    why_it_matters becomes null instead of failing the story. notes list fields that were
    quietly ignored (an invalid title or category keeps the collector's value).
    """
    reasons: list[str] = []
    notes: list[str] = []
    thin = is_thin(story)
    allowed = ai.allowed_numbers(input_texts(story), ai.date_numbers(story["date"]))
    copy_src = copy_sources(story)

    summary = ai.norm_ws(item.get("summary") if isinstance(item.get("summary"), str) else "")
    lo, hi = SUMMARY_WORDS_THIN if thin else SUMMARY_WORDS
    slo, shi = SUMMARY_SENTENCES_THIN if thin else SUMMARY_SENTENCES
    if not summary:
        reasons.append("summary is empty")
    else:
        n = ai.word_count(summary)
        if not lo <= n <= hi:
            reasons.append(f"summary is {n} words (want {'20-60' if thin else '45-90'})")
        ns = len(ai.sentences(summary))
        if not slo <= ns <= shi:
            reasons.append(f"summary has {ns} sentences (want {'1-3' if thin else '2-3'})")
        reasons += [f"summary {r}" for r in ai.prose_problems(summary, allowed=allowed, copy_sources=copy_src)]

    kp_in = item.get("key_points") if isinstance(item.get("key_points"), list) else []
    key_points: list[str] = []
    kp_reasons: list[str] = []
    for kp in kp_in:
        if not isinstance(kp, str):
            continue
        kp = ai.norm_ws(re.sub(r"^\s*(?:[-*•]|\d+[.)])\s+", "", kp)).rstrip(".;")
        if not kp:
            continue
        probs = ai.prose_problems(kp, allowed=allowed, copy_sources=copy_src)
        if ai.word_count(kp) > KEY_POINT_MAX_WORDS:
            probs.append(f"is {ai.word_count(kp)} words (max 18)")
        if probs:
            kp_reasons.append(f"key point '{kp[:40]}…' {probs[0]}")
        else:
            key_points.append(kp)
    kmin, kmax = KEY_POINTS_THIN if thin else KEY_POINTS
    key_points = key_points[:kmax]
    if kp_reasons and not salvage:
        reasons += kp_reasons
    elif len(key_points) < kmin:
        reasons.append(f"only {len(key_points)} usable key points (want {kmin}-{kmax})")

    why = ai.norm_ws(item.get("why_it_matters") if isinstance(item.get("why_it_matters"), str) else "")
    why_reasons = []
    if not why:
        why_reasons.append("why_it_matters is empty")
    else:
        if ai.word_count(why) > WHY_MAX_WORDS:
            why_reasons.append(f"why_it_matters is {ai.word_count(why)} words (max 35)")
        if len(ai.sentences(why)) > 1:
            why_reasons.append("why_it_matters is more than 1 sentence")
        why_reasons += [f"why_it_matters {r}" for r in ai.prose_problems(why, allowed=allowed, copy_sources=copy_src)]
    if why_reasons:
        if salvage:
            why = None
            notes.append("why_it_matters dropped: " + why_reasons[0])
        else:
            reasons += why_reasons

    outlook, outlook_reasons = check_outlook(item.get("outlook"), allowed, copy_src)
    if outlook_reasons:
        if salvage:
            outlook = None  # leave the field alone; pipeline/outlook.py or the build rules fill it
            notes.append("outlook dropped: " + outlook_reasons[0])
        else:
            reasons += outlook_reasons

    if reasons:
        return None, reasons, notes

    fields: dict = {"summary": summary, "key_points": key_points, "why_it_matters": why or None}
    if outlook is not None:
        fields["outlook"] = outlook

    original = ai.norm_ws(story["title"])
    title = ai.norm_ws(item.get("title") if isinstance(item.get("title"), str) else "")
    if title and title != original:
        tp = title_problems(title, story, allowed) + \
            [f"title {r}" for r in ai.prose_problems(title, allowed=allowed, copy_sources=[],
                                                      allow_question=True) if "numbers" not in r]
        if tp:
            notes.append("kept original title: " + tp[0])
        else:
            fields["title"] = title
    if "title" not in fields:
        stripped = strip_publisher_suffix(original, story)
        if stripped != original:
            fields["title"] = stripped

    cat = item.get("category")
    if cat in category_slugs():
        fields["category"] = cat
    else:
        notes.append(f"ignored invalid category {cat!r}")
    fields["tags"] = clean_tags(item.get("tags"), story.get("tags"))
    return fields, [], notes


def fallback_fields(story: dict) -> dict | None:
    """Deterministic write-up: cleaned feed description cut at a sentence boundary."""
    desc = description_of(story)
    if not desc or ai.norm_ws(desc).lower() == ai.norm_ws(story["title"]).lower():
        return None
    return {"summary": ai.truncate_sentences(desc, 70), "key_points": [], "why_it_matters": None,
            "ai": None}


# ---------------------------------------------------------------- batches


def _reason_key(r: str) -> str:
    """Group rejection reasons for the stats table: drop quoted text and numbers."""
    r = re.sub(r"key point '.*?…' ", "key point ", r)
    r = re.sub(r" '.*$| \(.*$|: .*$", "", r)
    return re.sub(r"\d+", "N", r)


class Stats:
    def __init__(self):
        self.c = Counter()
        self.reasons = Counter()
        self.by_provider = Counter()
        self.batch_secs: dict[str, list[float]] = {}
        self.lock = threading.Lock()
        self.log_fh = None

    def add(self, key, n=1):
        with self.lock:
            self.c[key] += n

    def reject(self, story_id, attempt, provider, reasons, item):
        with self.lock:
            for r in reasons:
                self.reasons[_reason_key(r)] += 1
            if self.log_fh:
                self.log_fh.write(json.dumps({"id": story_id, "attempt": attempt, "provider": provider,
                                              "reasons": reasons, "output": item}, ensure_ascii=False) + "\n")
                self.log_fh.flush()

    def note(self, notes):
        with self.lock:
            for n in notes:
                self.reasons["note: " + _reason_key(n)] += 1

    def timing(self, provider, secs):
        with self.lock:
            self.batch_secs.setdefault(provider, []).append(secs)


def call_batch(chain: ai.Chain, system: str, stories: list[dict], start: int,
               rejected: dict[str, list[str]] | None = None) -> tuple[dict[str, dict], ai.Provider]:
    items = []
    for s in stories:
        it = story_input(s)
        if rejected:
            it["rejected_because"] = rejected.get(s["id"], [])
        items.append(it)
    sys_text = system
    if rejected:
        sys_text = system + "\n\n# Second attempt\n" + (PROMPTS / "summarize_retry.md").read_text(encoding="utf-8")
    user = ("Write the AIForcasts fields for these stories. Input:\n"
            + json.dumps({"stories": items}, ensure_ascii=False, indent=1))
    out, provider = chain.complete_json(sys_text, user, output_schema(), start=start)
    entries = out.get("stories") if isinstance(out, dict) else None
    if not isinstance(entries, list):
        raise ai.AIError(f"{provider.name}: reply has no 'stories' list")
    by_id = {}
    for e in entries:
        if isinstance(e, dict) and isinstance(e.get("id"), str):
            by_id.setdefault(e["id"], e)
    return by_id, provider


def process_batch(idx: int, total: int, stories: list[dict], chain: ai.Chain, system: str,
                  stats: Stats, spread: bool, dry_run: bool) -> None:
    t0 = time.time()
    start = idx if spread else 0
    done: dict[str, tuple[dict, ai.Provider]] = {}
    pending = list(stories)
    used = "none"
    retry_reasons: dict[str, list[str]] = {}
    for attempt in (1, 2):
        if not pending or not chain.has_ai:
            break
        try:
            by_id, provider = call_batch(chain, system, pending, start, retry_reasons if attempt == 2 else None)
        except ai.AIError as e:
            print(f"  batch {idx + 1}: attempt {attempt} failed: {e}", file=sys.stderr)
            stats.add("provider_errors")
            if attempt == 1:
                continue  # one more try (the chain may move to the next provider)
            break
        used = provider.name
        nxt = []
        for s in pending:
            item = by_id.get(s["id"])
            if item is None:
                reasons = ["missing from the reply"]
                fields, notes = None, []
            else:
                fields, reasons, notes = validate(s, item, salvage=(attempt == 2))
            stats.note(notes)
            if fields is None:
                stats.reject(s["id"], attempt, provider.name, reasons, item)
                retry_reasons[s["id"]] = reasons
                nxt.append(s)
            else:
                done[s["id"]] = (fields, provider)
                stats.add("ai_ok_first" if attempt == 1 else "ai_ok_retry")
        pending = nxt
    stats.timing(used, time.time() - t0)

    at = ai.now_iso()
    written = 0
    for s in stories:
        if s["id"] in done:
            fields, provider = done[s["id"]]
            fields = dict(fields, ai={**provider.info(), "at": at, "version": VERSION}, updated=at)
            stats.by_provider[provider.name] += 1
        else:
            if s.get("summary") and s.get("ai"):
                stats.add("kept_old_ai_summary")  # a version upgrade failed: keep what we had
                continue
            fields = fallback_fields(s)
            if fields is None:
                stats.add("no_description_left_null")
                continue
            if s.get("summary") == fields["summary"] and s.get("ai") is None:
                stats.add("fallback_unchanged")
                continue
            fields["updated"] = at
            stats.add("fallback")
        if dry_run:
            print(json.dumps({"id": s["id"], "old_title": s["title"], **fields}, ensure_ascii=False, indent=1))
            continue
        res = commit(s, fields, require_pending=not s.get("_redo"))
        stats.add(res if res in ("written", "unchanged") else "skipped")
        written += res == "written"
    ok = sum(1 for s in stories if s["id"] in done)
    print(f"batch {idx + 1}/{total} {used:10} {len(stories)} stories {time.time() - t0:5.1f}s "
          f"ai={ok} fallback/left={len(stories) - ok} written={written}", file=sys.stderr, flush=True)


def select(args) -> list[dict]:
    stories = iter_stories(args.since, args.until)
    picked = []
    for s in stories:
        a = s.get("ai") or {}
        if args.redo:
            s["_redo"] = True
            picked.append(s)
        elif not s.get("summary"):
            picked.append(s)
        elif a and a.get("version") != VERSION:
            s["_redo"] = True
            picked.append(s)
        elif args.upgrade_fallbacks and not a:
            s["_redo"] = True
            picked.append(s)
        if args.limit and len(picked) >= args.limit:
            break
    return picked


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--provider", help="comma-separated provider chain (default: env AIF_AI_PROVIDERS "
                                       f"or {ai.DEFAULT_PROVIDERS})")
    ap.add_argument("--batch", type=int, default=8)
    ap.add_argument("--workers", type=int, default=1)
    ap.add_argument("--since")
    ap.add_argument("--until")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--redo", action="store_true", help="rewrite stories that already have a current AI summary")
    ap.add_argument("--upgrade-fallbacks", action="store_true",
                    help="also pick stories that only have the deterministic fallback summary (ai: null)")
    ap.add_argument("--spread", action="store_true",
                    help="rotate batches across all usable providers (each still falls back to the others)")
    ap.add_argument("--dry-run", action="store_true", help="print results, write nothing")
    ap.add_argument("--log", help="append every rejected model entry to this JSONL file")
    args = ap.parse_args(argv)

    chain = ai.Chain(args.provider)
    if not chain.has_ai and args.upgrade_fallbacks:
        args.upgrade_fallbacks = False  # nothing to upgrade them with
    picked = select(args)
    batches = [picked[i:i + args.batch] for i in range(0, len(picked), max(1, args.batch))]
    print(f"[summarize] {len(picked)} stories to do in {len(batches)} batches "
          f"({args.workers} workers)", file=sys.stderr, flush=True)
    stats = Stats()
    if args.log:
        stats.log_fh = open(args.log, "a", encoding="utf-8")
    system = system_prompt()
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
        futs = [ex.submit(process_batch, i, len(batches), b, chain, system, stats, args.spread, args.dry_run)
                for i, b in enumerate(batches)]
        for f in as_completed(futs):
            exc = f.exception()
            if exc:
                print(f"[summarize] batch crashed: {exc!r}", file=sys.stderr)
                stats.add("batch_crashed")
    secs = time.time() - t0
    if stats.log_fh:
        stats.log_fh.close()

    c = stats.c
    ai_ok = c["ai_ok_first"] + c["ai_ok_retry"]
    print("\n[summarize] done in %.1f min" % (secs / 60), file=sys.stderr)
    print(f"  stories picked     {len(picked)}", file=sys.stderr)
    print(f"  AI accepted        {ai_ok} (first try {c['ai_ok_first']}, after retry {c['ai_ok_retry']})", file=sys.stderr)
    print(f"  fallback summaries {c['fallback']} (+{c['fallback_unchanged']} unchanged, "
          f"{c['no_description_left_null']} left null, {c['kept_old_ai_summary']} kept older AI text)", file=sys.stderr)
    print(f"  files written      {c['written']} (unchanged {c['unchanged']}, skipped {c['skipped']})", file=sys.stderr)
    if secs > 0 and ai_ok:
        print(f"  throughput         {ai_ok / (secs / 60):.1f} AI stories/min", file=sys.stderr)
    for p, n in stats.by_provider.most_common():
        ts = stats.batch_secs.get(p, [])
        avg = sum(ts) / len(ts) if ts else 0
        print(f"  provider {p:12} {n} stories, {len(ts)} batches, {avg:.1f}s avg per batch", file=sys.stderr)
    if c["provider_errors"]:
        print(f"  provider errors    {c['provider_errors']}", file=sys.stderr)
    if stats.reasons:
        print("  rejections / notes:", file=sys.stderr)
        for r, n in stats.reasons.most_common(15):
            print(f"    {n:4}  {r}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
