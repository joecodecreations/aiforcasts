"""/consciousness/ — "Consciousness as an emergent and scalable property of intelligence", a theory by Joey Sanchez.

Hook: web/build.py calls build(ctx) for every web/pages_*.py in sorted order.

Inputs:
  * content/essays/consciousness.yaml   the essay (Joey's words, edited for clarity), figure text, the "where the science
                                         stands" context, sources and FAQ. Prose lives there, not in the template.
  * data/metrics/parameters.json         optional (Epoch AI, CC BY 4.0): the "connections at scale" figure reads the
                                         record-setting model sizes from it. Missing or malformed: the figure keeps the
                                         brain rows and says the model sizes are unavailable. AIF_METRICS_DIR overrides
                                         the folder, exactly as on /superintelligence/.

Outputs: /consciousness/ (Article + FAQPage + BreadcrumbList JSON-LD), ctx.sitemap, ctx.llms.
Every visual is server-rendered HTML/CSS or inline SVG and works without JavaScript.
"""
from __future__ import annotations

import importlib.util
import math
import random
import re
from datetime import date
from pathlib import Path

import markdown as md
import yaml

_spec = importlib.util.spec_from_file_location("aif_pages_si_lib_cx", Path(__file__).with_name("pages_si.py"))
si = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(si)

PATH = "/consciousness/"
CONTENT = Path(__file__).resolve().parent.parent / "content" / "essays" / "consciousness.yaml"
# Articles that argue one idea from the theory, each at /consciousness/<slug>/ (content/essays/<slug>.yaml).
ARTICLES = ["more-conscious-than-humans"]
ARTICLE_FIGS = ("spectrum", "scale", "potential", "chain", "dials", "looks", "roadmap")
WPM = 230
MON = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


# --------------------------------------------------------------------------- content

def smart(text: str) -> str:
    """Typographic quotes for plain-text fields (Markdown fields get the same from the smarty extension)."""
    text = re.sub(r"(\w)'", "\\1’", text)
    text = re.sub(r"'(?=\w)", "‘", text).replace("'", "’")
    text = re.sub(r'(^|[\s(\[])"', "\\1“", text)
    return text.replace('"', "”")


def _smarten(obj, key: str = ""):
    if isinstance(obj, str):
        return obj if key in ("url", "license_url") else smart(obj)
    if isinstance(obj, list):
        return [_smarten(x, key) for x in obj]
    if isinstance(obj, dict):
        return {k: _smarten(v, str(k)) for k, v in obj.items()}
    return obj


def load_content(path: Path = CONTENT) -> dict:
    return _smarten(yaml.safe_load(path.read_text(encoding="utf-8")) or {})


def mdx(text: str | None, inline: bool = False) -> str:
    html = md.markdown(str(text or ""), extensions=["extra", "sane_lists", "smarty"])
    if inline:
        html = re.sub(r"^<p>(.*)</p>$", r"\1", html.strip(), flags=re.S)
    return html


def words(text: str) -> int:
    return len(re.findall(r"[A-Za-z0-9’']+", re.sub(r"<[^>]+>|\]\([^)]*\)", " ", text or "")))


# --------------------------------------------------------------------------- numbers

def big_words(v: float) -> str:
    """8.6e10 -> '86 billion', 1.5e14 -> '150 trillion', 1.75e12 -> '1.75 trillion'."""
    for k, name in ((1e15, "quadrillion"), (1e12, "trillion"), (1e9, "billion"), (1e6, "million")):
        if abs(v) >= k:
            x = v / k
            x = round(x, -int(math.floor(math.log10(abs(x)))) + 2)
            s = f"{x:,.2f}".rstrip("0").rstrip(".")
            return f"{s} {name}"
    return f"{v:,.0f}"


def month_year(d: str) -> str:
    d = str(d or "")
    try:
        return f"{MON[int(d[5:7]) - 1]} {d[:4]}" if len(d) >= 7 else d[:4]
    except (ValueError, IndexError):
        return d[:4]


def model_records(m: dict | None, since: str = "2020-01-01", merge: float = 1.25, keep: int = 3) -> list[dict]:
    """Record-setting model sizes (running maximum over time) from a parameters metric.

    Frontier-flagged points are used when the file marks any; records within `merge`x of the next record are dropped so
    the bars don't repeat near-identical sizes. Returns at most `keep` rows, oldest first, newest record last.
    """
    if not m:
        return []
    pts = [p for p in (m.get("points") or []) if isinstance(p, dict)]
    clean = []
    for p in pts:
        try:
            v = float(p.get("v"))
        except (TypeError, ValueError):
            continue
        if v > 0 and v == v and v != float("inf") and p.get("d"):
            clean.append({**p, "v": v, "d": str(p["d"])})
    if any(p.get("frontier") for p in clean):
        clean = [p for p in clean if p.get("frontier")]
    clean.sort(key=lambda p: (p["d"], -p["v"]))
    recs, best = [], 0.0
    for p in clean:
        if p["v"] > best:
            best = p["v"]
            recs.append(p)
    recs = [p for p in recs if p["d"] >= since] or recs[-1:]
    out = []
    for i, p in enumerate(recs):
        nxt = recs[i + 1] if i + 1 < len(recs) else None
        if nxt and nxt["v"] <= p["v"] * merge:
            continue
        out.append(p)
    return out[-keep:]


def scale_figure(fig: dict, sources: dict, params: dict | None) -> dict:
    """Rows + log axis for the 'connections at scale' figure. Works with params=None (brain rows only)."""
    bio = [
        {"label": fig["neurons_label"], "v": float(fig["neurons_v"]), "src": sources.get(fig["neurons_src"], {}), "kind": "bio"},
        {"label": fig["synapses_label"], "v": float(fig["synapses_v"]), "src": sources.get(fig["synapses_src"], {}),
         "kind": "bio", "note": fig.get("synapses_note")},
    ]
    ai = [{"label": re.sub(r"\s*\((?:[A-Z][a-z]{2} )?\d{4}\)$", "", str(p.get("label") or "Model")), "org": str(p.get("org") or "").split(",")[0].strip(), "v": p["v"],
           "when": month_year(p["d"]), "kind": "ai"} for p in model_records(params)]
    rows = bio + ai
    lo = math.floor(math.log10(min(r["v"] for r in rows)))
    hi = math.ceil(math.log10(max(r["v"] for r in rows)))
    if hi - lo < 2:
        hi = lo + 2
    for r in rows:
        r["w"] = round(100 * (math.log10(r["v"]) - lo) / (hi - lo), 2)
        r["value"] = big_words(r["v"])
    ticks = [{"x": round(100 * i / (hi - lo), 3), "t": big_words(10 ** (lo + i))} for i in range(hi - lo + 1)]
    out = {"bio": bio, "ai": ai, "ticks": ticks, "decades": hi - lo, "ratio": None, "src": None, "trend": None, "notes": None}
    if ai and params:
        top = max(ai, key=lambda r: r["v"])
        out["ratio"] = {"x": round(bio[1]["v"] / top["v"]), "model": top["label"], "value": top["value"]}
        src = params.get("source") if isinstance(params.get("source"), dict) else {}
        out["src"] = src
        h = params.get("headline") if isinstance(params.get("headline"), dict) else {}
        t = params.get("trend") if isinstance(params.get("trend"), dict) else {}
        if h.get("value") and h.get("text"):
            out["trend"] = f"{h['value']} {h['text']}" + (f" since {str(t['from'])[:4]}" if t.get("from") else "")
        out["notes"] = params.get("notes")
    return out


# --------------------------------------------------------------------------- SVG geometry

def dial(v: float) -> dict:
    """Semicircle gauge (viewBox 0 0 120 70, centre 60,62, r 50) for a 0-100 reading."""
    v = max(0.0, min(100.0, float(v)))
    a = math.pi * (1 - v / 100)
    x, y = 60 + 50 * math.cos(a), 62 - 50 * math.sin(a)
    nx, ny = 60 + 38 * math.cos(a), 62 - 38 * math.sin(a)
    level = "high" if v >= 67 else "medium" if v >= 34 else "low"
    return {"v": round(v), "arc": f"M10 62 A50 50 0 0 1 {x:.2f} {y:.2f}", "nx": round(nx, 2), "ny": round(ny, 2), "level": level}


def network(w: int = 640, h: int = 320, n: int = 64, seed: int = 11) -> dict:
    """Decorative header art: nodes that grow denser and more connected from left to right (deterministic).

    Edges are merged into three opacity bands (one <path> each) to keep the markup small."""
    rnd = random.Random(seed)
    nodes = [(round(w * math.sqrt(rnd.random()), 1), round(14 + rnd.random() * (h - 28), 1)) for _ in range(n)]
    bands: list[list[str]] = [[], [], []]
    for i, (x1, y1) in enumerate(nodes):
        reach = 34 + 62 * (x1 / w)                     # longer reach (more connections) toward the right
        for x2, y2 in nodes[i + 1:]:
            if (x1 - x2) ** 2 + (y1 - y2) ** 2 < reach ** 2:
                bands[min(2, int(3 * min(x1, x2) / w))].append(f"M{x1:g} {y1:g}L{x2:g} {y2:g}")
    dots = [{"x": x, "y": y, "r": round(1.4 + 2.0 * x / w, 1), "o": round(0.35 + 0.6 * x / w, 2)} for x, y in nodes]
    return {"w": w, "h": h, "dots": dots,
            "edges": [{"d": "".join(b), "o": o} for b, o in zip(bands, (0.3, 0.5, 0.75)) if b]}


# --------------------------------------------------------------------------- page

def faq_ld(page_url: str, faq: list[dict]) -> dict:
    return {"@type": "FAQPage", "@id": page_url + "#faq",
            "mainEntity": [{"@type": "Question", "name": f["q"], "acceptedAnswer": {"@type": "Answer", "text": f["a"]}}
                           for f in faq]}


def _params(ctx) -> dict | None:
    try:
        metrics, _, _ = si.load_metrics(si.metrics_dir(ctx))
    except Exception:  # noqa: BLE001 — a bad metric folder must never break this page
        return None
    return next((m for m in metrics if str(m.get("id")) == "parameters"), None)


def build(ctx) -> None:
    c = load_content()
    sources = c.get("sources") or {}
    figs = c.get("figures") or {}
    params = _params(ctx)

    ideas = []
    for it in c.get("ideas") or []:
        ideas.append({**it, "html": mdx(it.get("body")), "id": f"idea-{it['n']}"})
    essay_text = " ".join([c.get("intro") or "", c.get("conclusion") or ""] + [it.get("body") or "" for it in ideas])
    n_words = words(essay_text)
    science = c.get("science") or {}
    sci_items = [{**s, "html": mdx(s.get("body")), "who_html": mdx(s.get("who"), inline=True),
                  "rel_html": mdx(s.get("relation"), inline=True),
                  "srcs": [dict(sources[k], key=k) for k in s.get("sources") or [] if k in sources]}
                 for s in science.get("items") or []]

    published = c.get("published") or ctx.build_time.date()
    updated = c.get("updated") or published
    pub = published if isinstance(published, date) else date.fromisoformat(str(published))
    upd = updated if isinstance(updated, date) else date.fromisoformat(str(updated))

    page_url = ctx.abs_url(ctx.u(PATH))
    og = ctx.abs_url(ctx.u("/static/img/og-consciousness.png"))
    if not (Path(ctx.web) / "static/img/og-consciousness.png").exists():
        og = ctx.abs_url(ctx.u(ctx.site.get("og_default") or "/static/img/og-default.png"))
    title = str(c["title"])
    description = " ".join(str(c.get("description") or c.get("dek") or "").split())
    faq = [f for f in c.get("faq") or [] if f.get("q") and f.get("a")]
    for f in faq:
        f["a"] = " ".join(str(f["a"]).split())

    article = {
        "@type": "Article", "@id": page_url + "#article", "headline": title[:110], "alternativeHeadline": c.get("subtitle"),
        "description": description, "url": page_url, "mainEntityOfPage": page_url, "image": [og],
        "datePublished": pub.isoformat(), "dateModified": upd.isoformat(), "inLanguage": "en",
        "author": {"@type": "Person", "name": c.get("author") or "Joey Sanchez"},
        "publisher": {"@id": f"{ctx.site_url}/#org"}, "isAccessibleForFree": True, "wordCount": n_words,
        "articleSection": "Predictions", "genre": "Essay",
        "about": [{"@type": "Thing", "name": "Consciousness"}, {"@type": "Thing", "name": "Artificial consciousness"},
                  {"@type": "Thing", "name": "Artificial intelligence"}],
        "citation": [s["url"] for s in sources.values() if s.get("url")]
                    + ([params["source"]["url"]] if params and isinstance(params.get("source"), dict) and params["source"].get("url") else []),
    }
    jsonld = ctx.ld(ctx.org_ld(), article, faq_ld(page_url, faq),
                    ctx.breadcrumbs_ld([("Home", "/"), ("Predictions", "/predictions/"), ("Consciousness", PATH)]))

    dials = figs.get("dials") or {}
    profiles = [{**p, "dials": [{**d, **dial((p.get("values") or {}).get(d["key"], 0))} for d in dials.get("dials") or []]}
                for p in dials.get("profiles") or []]

    articles = [build_article(ctx, slug, c, figs, sources, params, profiles) for slug in ARTICLES]
    ctx.render(
        "consciousness.html", PATH, articles=articles, title=title, description=description, og_image=og, og_type="article", jsonld=jsonld,
        c=c, ideas=ideas, intro_html=mdx(c.get("intro")), conclusion_html=mdx(c.get("conclusion")),
        status_html=mdx(c.get("status"), inline=True), science=science, science_intro=mdx(science.get("intro")),
        sci_items=sci_items, sources=sources, faq=faq, figs=figs, profiles=profiles,
        scale=scale_figure(figs["scale"], sources, params) if figs.get("scale") else None,
        net=network(), read_min=max(1, round(n_words / WPM)), pub=pub, upd=upd,
        pub_t=f"{MON[pub.month - 1]} {pub.day}, {pub.year}", upd_t=f"{MON[upd.month - 1]} {upd.day}, {upd.year}",
        cx_css_v=ctx.asset_hash(Path(ctx.web) / "static/css/consciousness.css"),
    )
    ctx.sitemap.append((PATH, ctx.build_time, "monthly"))
    ctx.llms.append(
        f"- [{title}]({page_url}): a theory by {c.get('author') or 'Joey Sanchez'}, presented as a hypothesis. Consciousness "
        "may be emergent, scalable and substrate independent, with potential set by connectivity and development shaped by "
        "learning and experience; nine ideas, seven figures (including brain synapses vs AI parameter counts from Epoch AI), and a "
        "neutral summary of where the science stands (Integrated Information Theory, Global Workspace Theory, the 2025 "
        "Cogitate adversarial test, the 2023 AI consciousness indicators report, the perturbational complexity index).")


def build_article(ctx, slug: str, essay: dict, figs: dict, sources: dict, params: dict | None, profiles: list) -> dict:
    """One-idea article at /consciousness/<slug>/, reusing the essay's figures. Returns a card for the essay page."""
    a = load_content(CONTENT.with_name(f"{slug}.yaml"))
    path = f"/consciousness/{a.get('slug') or slug}/"
    for key in ("title", "dek", "description", "intro", "sections", "conclusion"):
        if not a.get(key):
            raise ValueError(f"content/essays/{slug}.yaml: missing {key!r}")
    notes = a.get("figure_notes") or {}
    n_fig, sections = 0, []
    for s in a["sections"]:
        fig = s.get("figure")
        if fig and fig not in ARTICLE_FIGS:
            raise ValueError(f"{slug}: unknown figure {fig!r}")
        if fig:
            n_fig += 1
        missing = [k for k in s.get("sources") or [] if k not in sources]
        if missing:
            raise ValueError(f"{slug}: unknown source keys {missing}")
        sections.append({**s, "html": mdx(s.get("body")), "fig_n": n_fig if fig else None,
                         "fig": dict(figs.get(fig) or {}, lede=notes.get(fig) or (figs.get(fig) or {}).get("lede")) if fig else None,
                         "srcs": [dict(sources[k], key=k) for k in s.get("sources") or []]})
    text = " ".join([a["intro"], a["conclusion"]] + [s.get("body") or "" for s in a["sections"]])
    n_words = words(text)
    published = a.get("published") or ctx.build_time.date()
    updated = a.get("updated") or published
    pub = published if isinstance(published, date) else date.fromisoformat(str(published))
    upd = updated if isinstance(updated, date) else date.fromisoformat(str(updated))
    page_url = ctx.abs_url(ctx.u(path))
    og = ctx.abs_url(ctx.u(f"/static/img/og-{slug}.png"))
    if not (Path(ctx.web) / f"static/img/og-{slug}.png").exists():
        og = ctx.abs_url(ctx.u("/static/img/og-consciousness.png"))
    desc = " ".join(str(a["description"]).split())
    faq = [dict(f, a=" ".join(str(f["a"]).split())) for f in a.get("faq") or [] if f.get("q") and f.get("a")]
    used = [k for s in sections for k in (s.get("sources") or [])]
    if any(s.get("figure") == "scale" for s in sections):
        used += [figs["scale"].get("neurons_src"), figs["scale"].get("synapses_src")]
    cited = [dict(sources[k], key=k) for k in dict.fromkeys(k for k in used if k in sources)]
    article = {
        "@type": "Article", "@id": page_url + "#article", "headline": str(a["title"])[:110], "description": desc,
        "url": page_url, "mainEntityOfPage": page_url, "image": [og], "datePublished": pub.isoformat(),
        "dateModified": upd.isoformat(), "inLanguage": "en", "wordCount": n_words, "genre": "Opinion",
        "author": {"@type": "Person", "name": a.get("author") or "Joey Sanchez",
                   "url": ctx.abs_url(ctx.u("/about/joey-sanchez/"))},
        "publisher": {"@id": f"{ctx.site_url}/#org"}, "isAccessibleForFree": True,
        "isPartOf": {"@id": ctx.abs_url(ctx.u(PATH)) + "#article"},
        "about": [{"@type": "Thing", "name": "Artificial consciousness"}, {"@type": "Thing", "name": "Consciousness"},
                  {"@type": "Thing", "name": "Artificial intelligence"}],
        "citation": [s["url"] for s in cited if s.get("url")],
    }
    crumbs = ctx.breadcrumbs_ld([("Home", "/"), ("Consciousness", PATH), (str(a["title"]), path)])
    jsonld = ctx.ld(ctx.org_ld(), article, *( [faq_ld(page_url, faq)] if faq else [] ), crumbs)
    scale = scale_figure(figs["scale"], sources, params) if figs.get("scale") else None
    ctx.render(
        "consciousness_article.html", path, title=str(a["title"]), description=desc, og_image=og, og_type="article",
        jsonld=jsonld, a=a, sections=sections, intro_html=mdx(a["intro"]), conclusion_html=mdx(a["conclusion"]),
        faq=faq, cited=cited, scale=scale, profiles=profiles, net=network(seed=29), essay_title=essay.get("title"),
        read_min=max(1, round(n_words / WPM)), pub=pub, upd=upd,
        pub_t=f"{MON[pub.month - 1]} {pub.day}, {pub.year}", upd_t=f"{MON[upd.month - 1]} {upd.day}, {upd.year}",
        cx_css_v=ctx.asset_hash(Path(ctx.web) / "static/css/consciousness.css"),
    )
    ctx.sitemap.append((path, ctx.build_time, "monthly"))
    ctx.llms.append(f"- [{a['title']}]({page_url}): {desc}")
    return {"url": path, "title": a["title"], "dek": " ".join(str(a["dek"]).split()), "kicker": a.get("kicker")}
