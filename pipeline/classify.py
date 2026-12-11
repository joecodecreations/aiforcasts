"""Deterministic category + tags.

category(title, description, hints) -> slug from config/categories.yaml
  * keywords = categories.yaml + config/classify_extras.yaml (proposed additions, merge them upstream)
  * keywords match case-insensitively on word boundaries; trailing * = prefix; spaces also match "-";
    plain keywords also match their plural ("cancer" -> "cancers", "bill" -> "bills")
  * a title hit counts 3, a description hit 1 (distinct keywords per field); in a title, bare chip/robot
    company names and generic research words ("study", "researchers") count only 2, so they never
    beat a real field word ("AI misses breast cancers, study finds" is Biology)
  * overlapping matches: the longest keyword wins the span ("scaling laws" is research, not policy "law")
  * STOP_PHRASES are blanked first ("proof of concept" is not math, "at stake" is not funding)
  * hints: a feed's `category` adds 2, a source domain's category_hints entry adds 3
  * specific fields (math, biology, science, security, hacking, robotics, hardware, policy, funding)
    beat middle ones (research, open-source, safety, society), which beat generic ones
    (companies, products, models), once they reach a real hit (score >= 3); ties -> category order.
    With no real hit anywhere: highest score, ties -> specific > middle > generic, then category order
  * nothing scores -> "companies"

tags(title, description) -> up to 6 lowercase entity tags from config/entities.yaml
"""
from __future__ import annotations

import re
from functools import lru_cache

from .common import categories, load_yaml

SPECIFIC = ("math", "biology", "science", "security", "hacking", "robotics", "hardware", "legal", "policy", "funding")
MIDDLE = ("research", "open-source", "safety", "society")
GENERIC = ("companies", "products", "models")
FALLBACK = "companies"
TITLE_WEIGHT, DESC_WEIGHT, HINT_BONUS = 3, 1, 2
DOMAIN_HINT_BONUS = 3   # the link itself says what it is (arXiv paper, GitHub repo, security desk)
# Keywords that score less in a title: bare company names inside specific categories ("Nvidia releases
# a model" isn't Chips, "Waymo raises $16B" is Funding; "Nvidia unveils Rubin GPU" still is Chips) and the
# generic research words that ride along with a real field ("..., study finds").
LOW_TITLE_KEYWORDS = {"nvidia", "amd", "intel", "tsmc", "cerebras", "groq", "waymo", "optimus", "figure ai",
                      "study", "researchers", "research", "paper", "preprint", "dataset", "scientists"}
LOW_TITLE_WEIGHT = 2
QUALIFY = 3
MAX_TAGS = 6

STOP_PHRASES = [
    "proof of concept", "proof-of-concept", "proofs of concept", "proof of work", "proof-of-work",
    "at stake", "memory leak", "memory leaks", "heart attack", "heart attacks", "food poisoning",
    "computer virus", "computer viruses", "as a judge", "as-a-judge", "act as", "acts as", "acting as",
    "bill gates", "privacy policy", "usage policy", "cell phone", "cell phones", "cellphone", "cellphones",
    "cellular network", "market manipulation", "fusion 360", "lean into", "lean in", "lean on",
    "learning curve", "game changer", "drug dealer", "the act of", "in the act", "foundation model",
    "in a law firm", "law firm", "law firms", "weather the", "under attack from critics",
    "material impact", "stack overflow", "open source software", "app store", "hackathon",
    "high stakes", "high-stakes", "stakes are",
    "harmful manipulation", "emotional manipulation", "psychological manipulation", "media manipulation",
    "image manipulation", "manipulation of", "post-quantum", "post quantum",
]


NO_PLURAL = {"act"}   # "acts" is a verb far more often than a law


def _kw_pattern(kw: str) -> str:
    kw = kw.strip().lower()
    prefix = kw.endswith("*")
    if prefix:
        kw = kw[:-1]
    parts = [re.escape(p) for p in kw.split()]
    body = r"[\s\-]+".join(parts)
    plural = "" if kw in NO_PLURAL else r"(?:s|es)?"
    tail = (r"[\w.]*" if kw.endswith("-") else r"\w*") if prefix else plural + r"(?![\w])"
    return r"(?<![\w])" + body + tail


def _extras() -> dict:
    try:
        return (load_yaml("classify_extras.yaml") or {}).get("extra_keywords") or {}
    except FileNotFoundError:
        return {}


@lru_cache(maxsize=1)
def _compiled():
    cats = categories()
    extras = _extras()
    out = []
    for i, c in enumerate(cats):
        words = list(dict.fromkeys(list(c.get("keywords") or []) + list(extras.get(c["slug"]) or [])))
        kws = [(kw, re.compile(_kw_pattern(kw), re.I)) for kw in words]
        out.append((c["slug"], i, kws))
    stop = re.compile("|".join(r"(?<![\w])" + re.escape(s) + r"(?![\w])" for s in
                               sorted(STOP_PHRASES, key=len, reverse=True)), re.I)
    return out, stop


def _field_hits(text: str) -> dict[str, set[str]]:
    """category slug -> distinct keywords hit in text (longest match wins overlapping spans)."""
    cats, stop = _compiled()
    text = stop.sub(lambda m: " " * len(m.group(0)), text or "")
    matches = []
    for slug, _, kws in cats:
        for kw, rx in kws:
            for m in rx.finditer(text):
                matches.append((m.end() - m.start(), m.start(), m.end(), slug, kw))
    matches.sort(key=lambda x: (-x[0], x[1]))
    taken: list[tuple[int, int]] = []
    hits: dict[str, set[str]] = {}
    for _, s, e, slug, kw in matches:
        if any(s < te and ts < e for ts, te in taken if (ts, te) != (s, e)):
            continue
        taken.append((s, e))
        hits.setdefault(slug, set()).add(kw)
    return hits


def scores(title: str, description: str = "", hints=(), domain_hints=()) -> dict[str, int]:
    th, dh = _field_hits(title), _field_hits(description)
    out = {}
    for slug, _, _ in _compiled()[0]:
        t = th.get(slug, set())
        out[slug] = (TITLE_WEIGHT * len(t - LOW_TITLE_KEYWORDS) + LOW_TITLE_WEIGHT * len(t & LOW_TITLE_KEYWORDS)
                     + DESC_WEIGHT * len(dh.get(slug, ())))
    for h in hints or ():
        if h in out:
            out[h] += HINT_BONUS
    for h in domain_hints or ():
        if h in out:
            out[h] += DOMAIN_HINT_BONUS
    return out


def category(title: str, description: str = "", hints=(), domain_hints=()) -> str:
    sc = scores(title, description, hints, domain_hints)
    order = {slug: i for slug, i, _ in _compiled()[0]}
    if not any(sc.values()):
        return FALLBACK

    def best(group):
        cands = [s for s in group if sc.get(s, 0) >= QUALIFY]
        return min(cands, key=lambda s: (-sc[s], order[s])) if cands else None

    for group in (SPECIFIC, MIDDLE, GENERIC):
        pick = best(group)
        if pick:
            return pick
    # No real hit: highest score; ties prefer the more specific tier, then category order.
    tier = {s: 0 for s in SPECIFIC} | {s: 1 for s in MIDDLE} | {s: 2 for s in GENERIC}
    return min((s for s in sc if sc[s] > 0), key=lambda s: (-sc[s], tier.get(s, 1), order[s]))


# ---------------------------------------------------------------- tags

@lru_cache(maxsize=1)
def _entities():
    cfg = load_yaml("entities.yaml") or {}
    versioned = []
    for v in cfg.get("versioned") or []:
        flags = re.I if "i" in str(v.get("flags", "")) else 0
        versioned.append((re.compile(v["regex"], flags), v["tag"]))
    plain = []
    for e in cfg.get("entities") or []:
        flags = 0 if e.get("case") else re.I
        alts = "|".join(re.escape(m) for m in sorted(e["match"], key=len, reverse=True))
        plain.append((re.compile(r"(?<![\w])(?:" + alts + r")(?![\w])", flags), e["tag"]))
    return versioned, plain


def _norm_tag(t: str) -> str:
    return re.sub(r"[^a-z0-9.+]+", "-", t.lower()).strip("-.")


def _fill(template: str, m: re.Match) -> str:
    def rep(x):
        i = int(x.group(1))
        g = m.group(i) if i <= (m.re.groups or 0) else None
        return (g or "").lower()
    return re.sub(r"-*\{(\d)\}", lambda x: ("-" if x.group(0).startswith("-") and rep(x) else "") + rep(x), template)


@lru_cache(maxsize=1)
def _known():
    versioned, plain = _entities()
    names = {t for _, t in plain}
    pats = []
    for src_rx, tmpl in versioned:
        if "{" not in tmpl:
            names.add(tmpl)
            continue
        if re.fullmatch(r"\{\d\}", tmpl):
            # The whole tag is the matched name (o1, o3...): it must match the entity regex itself.
            pats.append(re.compile(r"^(?:" + src_rx.pattern + r")$", re.I))
            continue
        rx = ""
        for part in re.split(r"(-?\{\d\})", tmpl):
            if re.fullmatch(r"-?\{\d\}", part):
                rx += ("(?:-" if part.startswith("-") else "(?:") + r"[a-z0-9.+]+)?"
            else:
                rx += re.escape(part)
        pats.append(re.compile("^" + rx + "$"))
    return names, pats


def is_known_tag(tag: str) -> bool:
    """True if a tag can come from config/entities.yaml (plain entity or a versioned-model pattern).
    Anything else (domains, authors, free-form words) is not a valid tag."""
    names, pats = _known()
    t = (tag or "").strip()
    return bool(t) and (t in names or any(p.match(t) for p in pats))


def filter_tags(tag_list) -> list[str]:
    """Keep only dictionary tags, in order, deduped, max MAX_TAGS. For the AI layer's refined tags."""
    out = []
    for t in tag_list or []:
        t = _norm_tag(str(t))
        if is_known_tag(t) and t not in out:
            out.append(t)
    return out[:MAX_TAGS]


def tags(title: str, description: str = "", limit: int = MAX_TAGS) -> list[str]:
    versioned, plain = _entities()
    found: list[tuple[int, str]] = []
    for offset, text in ((0, title or ""), (100_000, description or "")):
        for rx, tmpl in versioned:
            for m in rx.finditer(text):
                found.append((offset + m.start(), _norm_tag(_fill(tmpl, m))))
        for rx, tag in plain:
            m = rx.search(text)
            if m:
                found.append((offset + m.start(), tag))
    found.sort(key=lambda x: x[0])
    out: list[str] = []
    for _, t in found:
        if t and t not in out:
            out.append(t)
    if any(t.startswith("gpt-") and t != "gpt-oss" for t in out) and "gpt" in out:
        out.remove("gpt")
    return out[:limit]


def story_hints(story: dict, feeds: dict[str, dict] | None = None) -> tuple[list[str], list[str]]:
    """(feed hints, domain hints) for a story, from its feed_ids and source URLs."""
    from . import domains
    feeds = feeds or {}
    fh = sorted({feeds[f]["category"] for f in (story.get("signals") or {}).get("feed_ids") or []
                 if f in feeds and feeds[f].get("category")})
    dh = sorted({h for h in (domains.category_hint(src.get("url", "")) for src in story.get("sources") or []) if h})
    return fh, dh


def classify_story(story: dict, feeds: dict[str, dict] | None = None) -> tuple[str, list[str]]:
    fh, dh = story_hints(story, feeds)
    desc = (story.get("signals") or {}).get("description") or ""
    return category(story["title"], desc, fh, dh), tags(story["title"], desc)


def main(argv=None) -> int:
    """python -m pipeline.classify --reclassify [--dry-run]
    Re-run category + tags on every story the AI layer hasn't touched (ai is null), e.g. after
    keyword changes. Stories with AI fields are left alone."""
    import argparse
    import collections
    import json

    from .common import load_stories
    from .feeds import feeds_by_id

    ap = argparse.ArgumentParser(description=main.__doc__)
    ap.add_argument("--reclassify", action="store_true", required=True)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    from .stories import update_file

    fmap = feeds_by_id()
    moves = collections.Counter()
    changed = 0

    def apply(s: dict) -> bool:
        nonlocal changed
        if s.get("ai") or s.get("origin") == "sample-fixture":
            return False
        cat, tg = classify_story(s, fmap)
        if (cat, tg) == (s.get("category"), s.get("tags")):
            return False
        if cat != s.get("category"):
            moves[f"{s.get('category')}->{cat}"] += 1
        s["category"], s["tags"] = cat, tg
        changed += 1
        return not args.dry_run

    for s in load_stories():
        update_file(s["_path"], apply)   # re-read just before writing: the AI layer may be running
    print(json.dumps({"changed": changed, "dry_run": args.dry_run, "moves": dict(moves.most_common(20))}))
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
