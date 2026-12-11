"""Joey's prediction tracker: /predictions/ (landing) and /predictions/<id>/ (one page per prediction).

Source: content/predictions/tracker.yaml (see the comment at its top). Each prediction and call is tied to news
on the site by keyword (`watch`) and category (`cats`, `scope_cats`). Markdown articles in content/predictions/
with `tracks: [<id>, ...]` are listed under those predictions as sub-articles.
"""
from __future__ import annotations

import re
from collections import defaultdict
from datetime import timedelta

import yaml

STATUS = {
    "happened": "Already happened",
    "happening": "Happening now",
    "imminent": "Imminent",
    "starting": "Starting now",
    "forecast": "Forecast",
}
STATUS_ORDER = list(STATUS)

# Cascade diagram layout: (column, row) per node; the edges come from each prediction's leads_to.
LAYOUT = {"ai": (0, 1.3), "job-loss": (1, 0.4), "hacking": (1, 2.4), "market-crash": (2, 0),
          "foreclosures": (2, 1.1), "housing-prices": (3, 1.1), "pain": (4, 1.1), "superintelligence": (4, 3.2)}
COL_W, ROW_H, NODE_W, NODE_H, PAD = 200, 78, 176, 62, 14


def parse_conf(raw, text: str | None = None) -> dict | None:
    """'100' / '>40' / '<5' -> {text: '100%'|'Over 40%'|'Under 5%', short, v, op, tier}."""
    if raw is None or str(raw).strip() == "":
        return {"text": text, "short": text, "v": None, "op": None, "tier": "text"} if text else None
    s = str(raw).strip().rstrip("%")
    op = s[0] if s[0] in "<>" else "="
    v = float(s.lstrip("<>").strip())
    if not 0 <= v <= 100:
        raise ValueError(f"confidence out of range: {raw!r}")
    word = {"<": "Under ", ">": "Over ", "=": ""}[op]
    sign = {"<": "<", ">": ">", "=": ""}[op]
    tier = "certain" if v >= 95 else "high" if v >= 60 else "mid" if v >= 25 else "low"
    return {"text": f"{word}{v:g}%", "short": f"{sign}{v:g}%", "v": v, "op": op, "tier": tier,
            "kind": {"<": "under", ">": "over", "=": "exact"}[op]}


def _terms_rx(words) -> re.Pattern | None:
    terms = sorted({str(w).lower().strip() for w in words or [] if str(w).strip()}, key=len, reverse=True)
    if not terms:
        return None
    return re.compile(r"(?<![a-z0-9])(?:" + "|".join(re.escape(t) for t in terms) + r")(?:s|es|ed|ing)?(?![a-z0-9])")


class Signals:
    """Keyword/category matching of stories to a prediction or call, with 30-day and 12-month counts."""

    def __init__(self, stories: list[dict], end):
        self.end = end
        # "Hacker News" is a source, not a hack: drop the phrase before matching.
        self.index = [(s, re.sub(r"hacker ?news", " ", f" {s['title']} {s.get('summary_text') or ''} "
                                 f"{' '.join(s.get('tags') or [])} ".lower())) for s in stories]
        self.rel: dict[str, int] = {}
        months, (y, m) = [], (end.year, end.month)
        for _ in range(12):
            months.append(f"{y:04d}-{m:02d}")
            y, m = (y - 1, 12) if m == 1 else (y, m - 1)
        self.months = list(reversed(months))

    def hits(self, node: dict) -> list[dict]:
        rx = _terms_rx(node.get("watch"))
        cats = set(node.get("cats") or [])
        scope = set(node.get("scope_cats") or [])
        need = _terms_rx(node.get("require"))   # the story must also mention one of these
        trx = _terms_rx(node.get("title_watch"))  # broad words that only count in the headline
        if not rx and not cats and not trx:
            return []
        out = []
        for s, txt in self.index:
            if scope and s["category"] not in scope:
                continue
            if need and not need.search(txt):
                continue
            found = set(m.group(0) for m in rx.finditer(txt)) if rx else set()
            title = re.sub(r"hacker ?news", " ", s["title"].lower())
            if trx and trx.search(title):
                found.add("title")
            if found or s["category"] in cats:
                # relevance: the headline names the topic (3), several distinct terms (up to 3), category (1)
                title_hit = bool((rx and rx.search(title)) or (trx and trx.search(title)))
                score = 3 * title_hit + min(len(found), 3) + (s["category"] in cats)
                self.rel[s["id"]] = max(self.rel.get(s["id"], 0), score)
                out.append(s)
        return out

    def summarize(self, hits: list[dict], latest_n: int = 3) -> dict:
        end = self.end
        d30 = sum(1 for s in hits if s["dt"] > end - timedelta(days=30))
        p30 = sum(1 for s in hits if end - timedelta(days=60) < s["dt"] <= end - timedelta(days=30))
        d90 = [s for s in hits if s["dt"] > end - timedelta(days=90)]
        by_month = defaultdict(int)
        for s in hits:
            by_month[s["day"][:7]] += 1
        series = [by_month.get(mo, 0) for mo in self.months]
        peak = max(series) or 1
        pool = d90 or hits
        latest = sorted(pool, key=lambda s: (self.rel.get(s["id"], 0), s.get("importance") or 0, s["dt"]),
                        reverse=True)[:latest_n]
        latest.sort(key=lambda s: s["dt"], reverse=True)
        return {"n30": d30, "p30": p30, "trend": d30 - p30, "total": len(hits), "n90": len(d90),
                "bad_pct90": round(100 * sum(1 for s in d90 if s.get("side") == "bad") / len(d90)) if d90 else None,
                "bars": [{"m": mo, "n": n, "h": round(100 * n / peak)} for mo, n in zip(self.months, series)],
                "latest": latest}


def _prep_call(c: dict, sig: Signals | None, depth: int = 0, require=None) -> dict:
    out = dict(c)
    if require and not out.get("require"):
        out["require"] = require
    out["conf"] = parse_conf(c.get("conf"), c.get("conf_text"))
    out["status_label"] = STATUS.get(c.get("status") or "", "")
    out["subs"] = [_prep_call(x, None, depth + 1) for x in c.get("subs") or []]
    if sig is not None and (out.get("watch") or out.get("cats") or out.get("title_watch")):
        out["_hits"] = sig.hits(out)  # `out`, not `c`: the call inherits its prediction's `require`
        out["signal"] = sig.summarize(out["_hits"], latest_n=2)
    return out


def _flatten(calls):
    for c in calls:
        yield c
        yield from _flatten(c.get("subs") or [])


def load_tracker(root) -> dict | None:
    path = root / "content" / "predictions" / "tracker.yaml"
    if not path.exists():
        return None
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    ids = [p["id"] for p in data.get("predictions") or []]
    if len(ids) != len(set(ids)):
        raise ValueError("tracker.yaml: duplicate prediction ids")
    for p in data.get("predictions") or []:
        for target in p.get("leads_to") or []:
            if target not in ids:
                raise ValueError(f"tracker.yaml: {p['id']} leads_to unknown id {target!r}")
    for it in (data.get("track_record") or {}).get("items") or []:
        if it.get("next") and it["next"] not in ids:
            raise ValueError(f"tracker.yaml: track_record {it.get('id')} next is unknown id {it['next']!r}")
    return data


def track_record(tracker: dict, stories: list[dict]) -> dict | None:
    """Calls already made that came true, each backed by stories from the archive (ids in `proof`)."""
    tr = tracker.get("track_record") or {}
    if not tr.get("items"):
        return None
    by_id = {s["id"]: s for s in stories}
    items = []
    for it in tr["items"]:
        missing = [i for i in it.get("proof") or [] if i not in by_id]
        if missing:
            raise ValueError(f"tracker.yaml: track_record {it.get('id')} proof ids not in the archive: {missing}")
        proof = sorted((by_id[i] for i in it.get("proof") or []), key=lambda s: s["dt"], reverse=True)
        items.append({**it, "proof": proof, "verdict": it.get("verdict") or "Came true"})
    return {**tr, "items": items}


def prepare(tracker: dict, stories: list[dict], posts: list[dict], end) -> dict:
    sig = Signals(stories, end)
    preds = []
    for p in tracker.get("predictions") or []:
        calls = [_prep_call(c, sig, require=p.get("require")) for c in p.get("calls") or []]
        own = sig.hits(p)
        seen = {s["id"] for s in own}
        pool = list(own)
        for c in _flatten(calls):
            for s in c.get("_hits") or []:
                if s["id"] not in seen:
                    seen.add(s["id"])
                    pool.append(s)
        pool.sort(key=lambda s: s["dt"], reverse=True)
        flat = list(_flatten(calls))
        groups = list(dict.fromkeys(c.get("group") or "" for c in calls))
        articles = [a for a in posts if p["id"] in (a.get("tracks") or []) or "all" in (a.get("tracks") or [])]
        extras = {}
        if p.get("takeoff"):
            extras["takeoff"] = {**p["takeoff"], "points": [{**t, "conf": parse_conf(t.get("conf"))}
                                                           for t in p["takeoff"].get("points") or []]}
        for key in ("offsets", "escape"):
            if p.get(key):
                items = []
                for it in p[key].get("items") or []:
                    it = dict(it)
                    if it.get("watch"):
                        it["signal"] = sig.summarize(sig.hits(it), latest_n=2)
                    items.append(it)
                extras[key] = {**p[key], "items": items}
        preds.append({
            **{k: v for k, v in p.items() if k not in ("calls", "takeoff", "offsets", "escape")},
            **extras,
            "url": f"/predictions/{p['id']}/",
            "conf": parse_conf(p.get("conf"), p.get("conf_text")),
            "status_label": STATUS.get(p.get("status") or "", ""),
            "calls": calls,
            "groups": groups,
            "n_calls": len(flat),
            "signal": sig.summarize(pool, latest_n=3),
            "news": pool[:24],
            "articles": articles,
        })
    by_id = {p["id"]: p for p in preds}
    for p in preds:
        p["leads_to_items"] = [by_id[t] for t in p.get("leads_to") or [] if t in by_id]
        p["fed_by"] = [q for q in preds if p["id"] in (q.get("leads_to") or [])]
    all_calls = [c for p in preds for c in _flatten(p["calls"])]
    status_counts = {k: sum(1 for c in all_calls if c.get("status") == k) for k in STATUS_ORDER}
    scorecard = {
        "predictions": len(preds),
        "calls": len(all_calls) + len(preds),
        "now": sum(1 for p in preds if p.get("status") in ("happened", "happening"))
        + sum(1 for c in all_calls if c.get("status") in ("happened", "happening")),
        "status": status_counts,
        "news30": len({s["id"] for p in preds for s in p["news"] if s["dt"] > end - timedelta(days=30)}),
    }
    record = track_record(tracker, stories)
    scorecard["record"] = len(record["items"]) if record else 0
    return {"preds": preds, "by_id": by_id, "scorecard": scorecard, "cascade": cascade(preds), "record": record}


def cascade(preds: list[dict]) -> dict:
    """SVG geometry for the 'how it cascades' diagram."""
    nodes, edges = {}, []
    for key, (col, row) in LAYOUT.items():
        x, y = PAD + col * COL_W, PAD + row * ROW_H
        nodes[key] = {"id": key, "x": x, "y": y, "w": NODE_W, "h": NODE_H}
    by_id = {p["id"]: p for p in preds}
    for key, n in nodes.items():
        p = by_id.get(key)
        n["label"] = p["short"] if p else "AI already released"
        n["conf"] = p["conf"] if p else None
        n["status"] = p.get("status") if p else "happening"
        n["href"] = f"#{key}" if p else None
    nodes = {k: v for k, v in nodes.items() if k == "ai" or k in by_id}

    def link(a, b, kind="cause"):
        """Curve between neighbours; an elbow into the target's top or bottom when the source is two or
        more columns back and above or below it (so the line never runs behind another box)."""
        if a not in nodes or b not in nodes:
            return
        s, t = nodes[a], nodes[b]
        x1, y1 = s["x"] + s["w"], s["y"] + s["h"] / 2
        far = t["x"] - (s["x"] + s["w"]) > COL_W
        if far and y1 < t["y"]:
            tx = t["x"] + t["w"] * 0.35
            d = f"M{x1:.0f} {y1:.0f} H{tx - 12:.0f} Q{tx:.0f} {y1:.0f} {tx:.0f} {y1 + 12:.0f} V{t['y'] - 7:.0f}"
        elif far and y1 > t["y"] + t["h"]:
            tx = t["x"] + t["w"] * 0.3
            d = f"M{x1:.0f} {y1:.0f} H{tx - 12:.0f} Q{tx:.0f} {y1:.0f} {tx:.0f} {y1 - 12:.0f} V{t['y'] + t['h'] + 7:.0f}"
        else:
            x2, y2 = t["x"], t["y"] + t["h"] / 2
            mx = (x1 + x2) / 2
            d = f"M{x1:.0f} {y1:.0f} C{mx:.0f} {y1:.0f} {mx:.0f} {y2:.0f} {x2 - 6:.0f} {y2:.0f}"
        edges.append({"d": d, "kind": kind})

    for root in ("job-loss", "hacking"):
        link("ai", root)
    for p in preds:
        for t in p.get("leads_to") or []:
            link(p["id"], t)
    if "superintelligence" in nodes and "pain" in nodes:
        s, t = nodes["superintelligence"], nodes["pain"]
        x = t["x"] + t["w"] * 0.7
        edges.append({"d": f"M{x:.0f} {s['y']:.0f} L{x:.0f} {t['y'] + t['h'] + 8:.0f}", "kind": "escape"})
    width = PAD * 2 + max(n["x"] + n["w"] for n in nodes.values())
    height = PAD * 2 + max(n["y"] + n["h"] for n in nodes.values())
    return {"nodes": list(nodes.values()), "edges": edges, "w": int(width), "h": int(height)}


def build(ctx) -> None:
    tracker = load_tracker(ctx.root)
    posts = list(getattr(ctx, "predictions", []) or [])
    css_v = ctx.asset_hash(ctx.web / "static/css/predictions.css")
    has_consc = (ctx.web / "pages_consciousness.py").exists()
    base_ld = [ctx.org_ld()]
    if not tracker:
        ctx.render("predictions.html", "/predictions/", posts=posts, t=None, pred_css_v=css_v, has_consc=has_consc,
                   title="AI predictions & forecasts",
                   description="Forecasts on where artificial intelligence is heading.",
                   og_image=ctx.abs_url(ctx.u("/static/img/og-predictions.png")),
                   jsonld=ctx.ld(*base_ld), feed_path="/predictions/feed.xml")
        return
    data = prepare(tracker, ctx.stories, posts, ctx.build_time)
    author = tracker.get("author") or "Joey Sanchez"
    th = tracker.get("thesis") or {}
    title = f"{author}'s AI predictions: jobs, markets, housing, hacking and superintelligence"
    desc = (f"{th.get('headline', '')} {author}'s tracked forecasts on AI job loss, a stock market crash, "
            "foreclosures, falling home prices, AI hacking and superintelligence, with confidence levels and "
            "the news that supports each one.").strip()
    item_list = {"@type": "ItemList", "name": f"{author}'s AI predictions",
                 "itemListElement": [{"@type": "ListItem", "position": i + 1, "name": p["title"],
                                      "url": ctx.abs_url(ctx.u(p["url"]))} for i, p in enumerate(data["preds"])]}
    terms = {"@type": "DefinedTermSet", "name": "AI prediction terms",
             "hasDefinedTerm": [{"@type": "DefinedTerm", "name": d["term"], "description": d["text"]}
                                for d in tracker.get("definitions") or []]}
    page = {"@type": "CollectionPage", "name": title, "description": desc,
            "url": ctx.abs_url(ctx.u("/predictions/")), "dateModified": str(tracker.get("updated") or ""),
            "author": {"@type": "Person", "name": author, "url": ctx.abs_url(ctx.u("/about/joey-sanchez/"))}}
    has_about = (ctx.web / "pages_about.py").exists()
    about_url = "/about/joey-sanchez/"
    common = dict(t=tracker, posts=posts, pred_css_v=css_v, has_consc=has_consc, status_names=STATUS,
                  has_about=has_about, about_url=about_url, **data)
    ctx.render(
        "predictions.html", "/predictions/", title=title, description=desc,
        og_image=ctx.abs_url(ctx.u("/static/img/og-predictions.png")),
        jsonld=ctx.ld(*base_ld, page, item_list, terms,
                      ctx.breadcrumbs_ld([("Home", "/"), ("Predictions", "/predictions/")])),
        feed_path="/predictions/feed.xml", **common)
    taken = {p.get("slug") for p in posts}
    for p in data["preds"]:
        if p["id"] in taken:
            raise ValueError(f"tracker id {p['id']!r} collides with a prediction article slug")
        ptitle = f"{p['title']}: {author}'s AI prediction"
        pdesc = f"{p['claim']} Confidence: {p['conf']['text'] if p['conf'] else 'n/a'}. Tracked against the news on {ctx.site['name']}."
        art = {"@type": "Article", "headline": ptitle, "description": pdesc, "url": ctx.abs_url(ctx.u(p["url"])),
               "dateModified": str(tracker.get("updated") or ""), "author": {"@type": "Person", "name": author, "url": ctx.abs_url(ctx.u("/about/joey-sanchez/"))},
               "publisher": {"@id": f"{ctx.site_url}/#org"}}
        ctx.render("prediction_track.html", p["url"], p=p, title=ptitle, description=pdesc, og_type="article",
                   og_image=ctx.abs_url(ctx.u("/static/img/og-predictions.png")),
                   jsonld=ctx.ld(*base_ld, art, ctx.breadcrumbs_ld([("Home", "/"), ("Predictions", "/predictions/"),
                                                                    (p["title"], p["url"])])),
                   **common)
        ctx.sitemap.append((p["url"], ctx.build_time, "daily"))
    ctx.llms.extend(f"- [{p['title']}]({ctx.abs_url(ctx.u(p['url']))}): {p['claim']}" for p in data["preds"])
