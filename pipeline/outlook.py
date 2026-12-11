"""Good AI vs Bad AI outlook for every story.

Every story sits on one side of the site's split:
  good  - the story points toward a better, "utopian" AI future (cures, discoveries, access, safety progress)
  bad   - it points toward a worse, "dystopian" one (weapons, surveillance, scams, job loss, loss of control)

`score` runs from -100 (strongly bad) to +100 (strongly good); `side` is "good" when score >= 0.

Two layers, as with summaries:
  * rules (this module, deterministic): weighted phrase lexicon + a per-category prior. The site
    computes it at build time for any story without an AI outlook, so rule changes apply everywhere.
  * ai: summarize writes {"side","score","why","by":"ai"} for new stories; `--ai` below backfills the
    outlook alone for stories summarized before the field existed.

  python -m pipeline.outlook --stats                 # rules vs stored AI outlooks, side shares
  python -m pipeline.outlook --ai [--since YYYY-MM-DD] [--limit N] [--workers 3] [--batch 25]
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pipeline.common import ROOT, STORY_KEYS, load_stories, story_path  # noqa: E402

VERSION = 1

# Category priors: where a story with no other signal leans.
CATEGORY_PRIOR = {
    "biology": 14, "math": 12, "science": 12, "research": 6, "open-source": 6, "robotics": 3,
    "models": 4, "products": 4, "hardware": 2, "funding": 2, "companies": 1,
    "legal": -2, "policy": -3, "society": -8, "safety": -12, "security": -12, "hacking": -18,
}

# (pattern, weight). Patterns are regex fragments matched on word boundaries, case-insensitive.
GOOD_TERMS: list[tuple[str, int]] = [
    # health and biology
    (r"cures?|cured", 14), (r"treatments?|therap(?:y|ies)", 8), (r"diagnos(?:e|es|is|ing|tic)", 8),
    (r"detects? (?:cancer|disease|tumou?rs?|sepsis|stroke)", 14), (r"early detection", 12),
    (r"drug discovery|new drugs?|antibiotics?|vaccines?", 12), (r"protein (?:design|folding|structure)s?", 10),
    (r"alphafold", 10), (r"saves? lives|life-?saving", 16), (r"patients?", 4),
    (r"alzheimer'?s|parkinson'?s|cancers?", 4), (r"paraly[sz]ed|prosthe(?:tic|sis)|restores? (?:speech|sight|movement)", 14),
    (r"blind|deaf|disabilit(?:y|ies)|accessib(?:le|ility)", 8),
    # science, math, discovery
    (r"breakthroughs?", 8), (r"discover(?:s|ed|y|ies)?", 7), (r"solves?|solved", 9),
    (r"proofs? of|proves?|proved|theorems?", 7), (r"open problems?|erd[őo]s|conjectures?", 8),
    (r"nobel|fields medal|gold medal|olympiad", 9), (r"new materials?|materials discovery", 9),
    (r"fusion|climate|carbon capture|renewable", 7), (r"weather forecast(?:s|ing)?|earthquakes?|wildfires?|floods?|hurricanes?", 6),
    (r"scientific discovery|accelerat(?:e|es|ing) (?:science|research|discovery)", 10),
    # access, abundance, empowerment
    (r"open[- ]source[sd]?|open[- ]weights?|open models?", 6), (r"free (?:for|to)|free tier|now free", 5),
    (r"cheaper|lower cost|price cuts?|cuts? (?:costs?|prices?)", 6), (r"democratiz(?:e|es|ing)", 8),
    (r"education|tutors?|students? learn", 5), (r"translat(?:e|ion|es) .*languages?|low-resource languages?", 6),
    (r"productivity|time sav(?:ed|ing)|efficien(?:t|cy)", 4), (r"helps?|helping|assist(?:s|ant)?", 2),
    (r"farm(?:ers|ing)|crops?|food security|agricultur(?:e|al)", 6), (r"rescue|search and rescue|disaster response", 8),
    # safety progress
    (r"interpretability|alignment research|safety research|safer|safety (?:improvements?|gains?)", 6),
    (r"guardrails?|protects?|protecting|defen[cs]e|patch(?:es|ed)?|fix(?:es|ed)", 3),
    (r"record|state[- ]of[- ]the[- ]art|beats?|outperforms?|surpass(?:es)?", 3),
]

BAD_TERMS: list[tuple[str, int]] = [
    # violence, weapons, war
    (r"kill(?:s|ed|ing|er)?|lethal|deadly", 16), (r"weapons?|weaponi[sz](?:e|ed|ing)|bioweapons?|chemical weapons?", 16),
    (r"autonomous weapons?|killer robots?|drone strikes?|targeting", 16), (r"militar(?:y|ies)|pentagon|warfare|war\b|wars\b", 8),
    # surveillance, control
    (r"surveil(?:lance|s|ling)?|mass surveillance|spy(?:ing|ware)?|tracking people", 14),
    (r"facial recognition", 10), (r"wrongful(?:ly)? (?:arrest|accus)\w*|wrongly arrested", 16),
    (r"censor(?:ship|ed|s)?|propaganda|authoritarian", 10), (r"police|predictive policing", 4),
    # crime, scams, cyber
    (r"scams?|scammers?|fraud(?:sters?)?|phishing", 12), (r"malware|ransomware|botnets?|trojans?", 12),
    (r"exploits?|exploited|vulnerabilit(?:y|ies)|zero-?days?|cves?\b", 7), (r"hack(?:s|ed|ers?|ing)?\b|breach(?:es|ed)?", 8),
    (r"cyber-?attacks?|attacks?|attackers?", 7), (r"leak(?:s|ed)?|stolen|steals?|theft|exfiltrat\w+", 8),
    (r"jailbreak(?:s|ing)?|prompt injection", 7), (r"backdoors?|poison(?:ing|ed)?", 8),
    # deception, misinformation
    (r"deepfakes?|non-?consensual|nudify|nude images?", 14), (r"misinformation|disinformation|fake news", 12),
    (r"election (?:interference|meddling)|manipulat(?:e|es|ion|ing)", 9), (r"deceptive|deception|deceiv(?:e|es|ing)|lies|lying", 10),
    (r"hallucinat(?:e|es|ion|ions|ing)|fabricat(?:e|ed|es|ion)", 6), (r"slop|spam(?:mers?)?|ai-?generated (?:spam|junk)", 7),
    # loss of control, existential
    (r"extinction|existential (?:risk|threat)|doom|p\(doom\)", 16), (r"takeover|out of control|rogue|uncontroll(?:ed|able)", 14),
    (r"scheming|sabotag(?:e|es|ing)|blackmail(?:s|ed)?|power-?seeking|self-?replicat\w+|escape(?:s|d)? (?:the )?sandbox", 14),
    (r"arms race|race to the bottom", 10), (r"superintelligence risks?|dangerous capabilit(?:y|ies)", 12),
    # harm to people
    (r"suicides?|self-?harm|died|deaths?|dead\b", 14), (r"csam|child (?:sexual )?abuse|grooming|harm(?:s|ed|ful)? (?:to )?(?:kids|children|teens|minors)", 18),
    (r"harass(?:ment|ed|ing)|abuse|abusive", 9), (r"addict(?:ive|ion|ed)|mental health crisis|psychosis", 9),
    (r"bias(?:ed)?|discriminat(?:e|es|ion|ory)|racis[mt]|sexis[mt]", 8), (r"harms?|harmful|dangerous|danger", 6),
    (r"lawsuits?|sues?|sued|suing", 5), (r"copyright infringement|pirat(?:ed|ing|es)|plagiari[sz]\w+", 6),
    # jobs and economy
    (r"layoffs?|laid off|lay off|job cuts?|cuts? \d[\d,]* jobs|job loss(?:es)?|unemployment|replac(?:e|es|ed|ing) (?:workers|jobs|humans|staff)", 12),
    (r"bubble|crash(?:es|ed)?|collapse(?:s|d)?|bankrupt\w*", 7), (r"monopol(?:y|ies|istic)|antitrust", 6),
    # resources
    (r"emissions|carbon footprint|water use|drain(?:s|ing)? (?:water|power)|power grid strain|energy (?:crisis|consumption|use)", 7),
    (r"outages?|fail(?:s|ed|ure|ures)|errors?|mistakes?|bugs?\b|broke|broken", 4),
    (r"privacy (?:violation|risk|concern)s?|data harvesting|scrap(?:ed|ing) (?:without|personal)", 8),
    (r"bans?|banned|shut(?:s|ting)? down|crackdown", 3), (r"warns?|warning|alarm(?:ing)?|threat(?:s|ens)?|risks?", 4),
    (r"cheat(?:s|ing|ed)?", 6),
]

# Phrases that contain a bad/good word but mean the opposite or nothing (checked first, removed).
NEUTRALIZE = [
    r"proof of concept", r"memory leak", r"llm-as-a-judge", r"at stake", r"bug bounty",
    r"attack surface reduction", r"red[- ]team(?:ing|ers)?", r"fixes? (?:the )?(?:bugs?|vulnerabilit(?:y|ies))",
    r"patch(?:es|ed)? (?:a |the )?(?:bugs?|vulnerabilit(?:y|ies)|flaws?)", r"detects? (?:malware|fraud|scams?|deepfakes?|phishing)",
    r"(?:fights?|stops?|blocks?|prevents?|catches?|against) (?:malware|fraud|scams?|deepfakes?|phishing|attacks?)",
    r"error[- ]correct(?:ion|ing)", r"kill switch",
]

# Defensive phrasing flips a bad hit into a good one.
DEFENSE = re.compile(
    r"\b(detects?|detecting|blocks?|blocking|stops?|stopping|prevents?|preventing|catches?|fights?|"
    r"fighting|against|defend(?:s|ing)?|protects?|protecting|safeguards?|mitigat(?:e|es|ing))\b", re.I)


def _compile(terms):
    return [(re.compile(r"(?<![\w-])(?:" + p + r")(?![\w])", re.I), w, p) for p, w in terms]


_GOOD = _compile(GOOD_TERMS)
_BAD = _compile(BAD_TERMS)
_NEUTRAL = re.compile(r"(?<![\w-])(?:" + "|".join(NEUTRALIZE) + r")(?![\w])", re.I)


def _hits(text: str, compiled) -> list[tuple[str, int]]:
    out = []
    for rx, w, _p in compiled:
        m = rx.search(text)
        if m:
            out.append((m.group(0).lower(), w))
    return out


def text_of(story: dict) -> tuple[str, str]:
    title = story.get("title") or ""
    body_parts = [story.get("summary") or "", story.get("why_it_matters") or ""]
    body_parts += [k for k in (story.get("key_points") or []) if isinstance(k, str)]
    for src in story.get("sources") or []:
        if isinstance(src, dict):
            body_parts.append(src.get("description") or "")
            if not story.get("summary"):
                body_parts.append(src.get("title") or "")
    return title, " ".join(p for p in body_parts if p)


def rules_outlook(story: dict) -> dict:
    """Deterministic outlook: lexicon hits (title counts 1.5x) + category prior, squashed to -100..100."""
    title, body = text_of(story)
    title_n, body_n = _NEUTRAL.sub(" ", title), _NEUTRAL.sub(" ", body)
    defensive = bool(DEFENSE.search(title_n))
    raw = float(CATEGORY_PRIOR.get(story.get("category") or "", 0))
    good_hits, bad_hits = [], []
    for text, mult in ((title_n, 1.5), (body_n, 1.0)):
        for word, w in _hits(text, _GOOD):
            raw += w * mult
            good_hits.append((word, w * mult))
        for word, w in _hits(text, _BAD):
            if defensive and mult == 1.5:
                raw += w * 0.5  # "AI that detects deepfakes" points the good way
                good_hits.append((word, w * 0.5))
            else:
                raw -= w * mult
                bad_hits.append((word, w * mult))
    score = int(round(100 * math.tanh(raw / 40.0)))
    side = "good" if score >= 0 else "bad"
    hits = sorted(good_hits if side == "good" else bad_hits, key=lambda x: -x[1])
    words = list(dict.fromkeys(w for w, _ in hits))[:3]
    if words:
        why = ("Signals: " if side == "good" else "Warning signs: ") + ", ".join(words)
    else:
        why = "No strong signal either way; leans by field"
    return {"side": side, "score": score, "why": why, "by": "rules"}


def valid_outlook(o) -> bool:
    return (isinstance(o, dict) and o.get("side") in ("good", "bad") and isinstance(o.get("score"), int)
            and -100 <= o["score"] <= 100 and (o["side"] == "good") == (o["score"] >= 0))


def outlook_for(story: dict) -> dict:
    """The outlook the site shows: a stored AI outlook if valid, else the rules outlook."""
    o = story.get("outlook")
    if valid_outlook(o) and o.get("by") == "ai":
        return o
    return rules_outlook(story)


# ---------------------------------------------------------------- AI backfill (outlook only)

PROMPT = """You sort AI news for AIForcasts into two sides of one question: is this story a sign of a GOOD AI future or a BAD one?

GOOD (utopian direction): AI curing or diagnosing disease, accelerating science or math, cheaper and wider access, open models, safety and alignment progress, defending against attacks, productivity that helps people, disaster prediction, accessibility.
BAD (dystopian direction): weapons and military targeting, surveillance and wrongful arrests, scams, malware and AI-powered hacking, deepfakes and misinformation, job losses, deception, scheming or loss of control, concentration of power, harms to children or vulnerable people, energy/water strain, reckless racing.

Routine product or model launches lean mildly GOOD (+5 to +25) unless the story itself is about a harm. Lawsuits, bans and regulation: judge by the harm or remedy the story centres on. A security story about a new defense is GOOD; one about a new attack is BAD.

For each story return: id, side ("good" or "bad"), score (integer -100..100; positive = good future, negative = bad; magnitude = how strongly the story points that way; side must match the sign, 0 counts as good), why (max 20 words, neutral and factual, says what in the story points that way; no hype, no first person).

Reply with JSON only: {"stories":[{"id":"...","side":"good","score":35,"why":"..."}]}"""

SCHEMA = {"type": "object", "properties": {"stories": {"type": "array", "items": {
    "type": "object", "required": ["id", "side", "score", "why"],
    "properties": {"id": {"type": "string"}, "side": {"type": "string", "enum": ["good", "bad"]},
                   "score": {"type": "integer"}, "why": {"type": "string"}}}}}}

_lock = threading.Lock()


def clean_ai(item: dict) -> dict | None:
    try:
        score = int(round(float(item.get("score"))))
    except (TypeError, ValueError):
        return None
    score = max(-100, min(100, score))
    side = "good" if score >= 0 else "bad"
    if item.get("side") in ("good", "bad") and item["side"] != side:
        # The model's side wins over a sign slip on small scores; flip the sign to match.
        if abs(score) <= 15:
            score = abs(score) if item["side"] == "good" else -max(1, abs(score))
            side = item["side"]
        else:
            return None
    why = re.sub(r"\s+", " ", str(item.get("why") or "")).strip().rstrip(".")
    if not why or len(why.split()) > 28 or re.search(r"https?://|\*\*|`", why):
        return None
    return {"side": side, "score": score, "why": why, "by": "ai"}


def commit_outlook(path, story_id: str, outlook: dict) -> str:
    path = Path(path)
    if not path.is_absolute():
        path = ROOT / path
    with _lock:
        try:
            cur = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return "vanished"
        if cur.get("id") != story_id:
            return "moved"
        if valid_outlook(cur.get("outlook")) and (cur.get("outlook") or {}).get("by") == "ai":
            return "has_ai"
        cur["outlook"] = outlook
        clean = {k: cur.get(k) for k in STORY_KEYS}
        if story_path(clean) != path:
            return "path_changed"
        text = json.dumps(clean, ensure_ascii=False, indent=2) + "\n"
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)
        return "written"


def ai_input(s: dict) -> dict:
    title, body = text_of(s)
    return {"id": s["id"], "title": title, "category": s.get("category"), "text": body[:700]}


def run_ai(args) -> int:
    from pipeline import ai  # local import: the rules path must not need AI deps

    chain = ai.Chain(args.provider)
    if not chain.has_ai:
        print("no AI provider available", file=sys.stderr)
        return 1
    todo = []
    for s in load_stories():
        o = s.get("outlook")
        if valid_outlook(o) and o.get("by") == "ai":
            continue
        if args.since and s["date"][:10] < args.since:
            continue
        if args.need_summary and not s.get("summary"):
            continue
        todo.append(s)
    todo = todo[: args.limit] if args.limit else todo
    batches = [todo[i:i + args.batch] for i in range(0, len(todo), args.batch)]
    print(f"[outlook] {len(todo)} stories in {len(batches)} batches", file=sys.stderr, flush=True)
    stats = {"written": 0, "rejected": 0, "failed_batches": 0}

    def work(idx_batch):
        idx, batch = idx_batch
        t0 = time.time()
        user = "Stories:\n" + json.dumps({"stories": [ai_input(s) for s in batch]}, ensure_ascii=False)
        try:
            out, prov = chain.complete_json(PROMPT, user, SCHEMA, start=idx if args.spread else 0)
        except ai.AIError as e:
            stats["failed_batches"] += 1
            print(f"  batch {idx + 1}: failed: {e}", file=sys.stderr, flush=True)
            return
        by_id = {e.get("id"): e for e in (out.get("stories") or []) if isinstance(e, dict)}
        w = 0
        for s in batch:
            o = clean_ai(by_id.get(s["id"]) or {})
            if not o:
                stats["rejected"] += 1
                continue
            if commit_outlook(s["_path"], s["id"], o) == "written":
                w += 1
        stats["written"] += w
        print(f"  batch {idx + 1}/{len(batches)} {prov.name} {time.time() - t0:5.1f}s written={w}/{len(batch)}",
              file=sys.stderr, flush=True)

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        list(pool.map(work, enumerate(batches)))
    print(json.dumps(stats))
    return 0


def stats() -> None:
    stories = load_stories()
    from collections import Counter
    sides, by_cat, agree, n_ai = Counter(), {}, 0, 0
    for s in stories:
        o = outlook_for(s)
        sides[o["side"]] += 1
        by_cat.setdefault(s["category"], Counter())[o["side"]] += 1
        if o["by"] == "ai":
            n_ai += 1
            agree += rules_outlook(s)["side"] == o["side"]
    total = sum(sides.values()) or 1
    print(json.dumps({"stories": total, "good_pct": round(100 * sides["good"] / total, 1), "ai_outlooks": n_ai,
                      "rules_agree_with_ai_pct": round(100 * agree / n_ai, 1) if n_ai else None,
                      "by_category": {c: f"{v['good']}/{v['bad']}" for c, v in sorted(by_cat.items())}}, indent=1))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--stats", action="store_true")
    ap.add_argument("--ai", action="store_true", help="backfill AI outlooks")
    ap.add_argument("--provider", default=None, help="provider chain, e.g. cli:agy,cli:grok")
    ap.add_argument("--since", help="only stories on/after YYYY-MM-DD")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--batch", type=int, default=25)
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--spread", action="store_true", help="rotate providers across batches")
    ap.add_argument("--need-summary", action="store_true", help="only stories that already have a summary")
    ap.add_argument("--show", type=int, default=0, help="print N random rules outlooks")
    a = ap.parse_args(argv)
    if a.ai:
        return run_ai(a)
    if a.show:
        import random
        st = load_stories()
        random.seed(7)
        for s in random.sample(st, min(a.show, len(st))):
            o = rules_outlook(s)
            print(f"{o['score']:+4d} {o['side']:4} [{s['category']}] {s['title'][:90]}  -- {o['why']}")
        return 0
    stats()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
