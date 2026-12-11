"""/benchmarks/ — "AI benchmarks: how good is AI, test by test".

Hook: web/build.py calls build(ctx) for every web/pages_*.py in sorted order (this one runs before pages_data / pages_si).

Inputs (all optional; a missing or malformed file just drops its section):
  * data/metrics/benchmarks.json          best-to-date score series, one per general benchmark (pct, 0-100)
  * data/metrics/capabilities-index.json  Epoch Capabilities Index, the "overall" score
  * data/metrics/metr-time-horizon.json   METR 50% task horizon
  * data/metrics/legal-*.json             legal AI datasets (same contract as every metric file), each charted as-is
  * ctx.stories                           "benchmark news"
  AIF_METRICS_DIR overrides the folder (tests / fixtures), exactly as on /superintelligence/.

Outputs: /benchmarks/, ctx.home["bench"] (glance card), ctx.sitemap, ctx.llms. The JSON files themselves are published to
/data/metrics/ by pages_si. Every number is read from a metric file or counted from the stories.
"""
from __future__ import annotations

import importlib.util
import re
from pathlib import Path

_spec = importlib.util.spec_from_file_location("aif_pages_si_lib", Path(__file__).with_name("pages_si.py"))
si = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(si)
pd = si.pd

PATH = "/benchmarks/"
TITLE = "AI benchmarks: how good is AI, test by test"

# Stories about benchmark results. Acronyms are case-sensitive so "metr" in "metric" or "aime" in a name don't count.
NEWS_I = re.compile(r"swe-?bench|\bgpqa\b|frontiermath|arc-agi|humanity'?s last exam|\bmmlu\b|legalbench|\bbar exams?\b|"
                    r"\bbenchmark(s|ed|ing)?\b", re.I)
NEWS_C = re.compile(r"\bMETR\b|\bAIME\b|\bHLE\b")

# What each test measures. Matched against a series/metric id, key or name; only tests with data on the page are shown.
GLOSSARY = [
    (r"gpqa", "GPQA Diamond",
     "Multiple-choice questions in biology, physics and chemistry, written and checked by people with PhDs in those fields "
     "and built to be hard to answer by searching the web. Guessing at random scores 25%."),
    (r"math.?level.?5|math-level-5|\bmath\b.*5", "MATH Level 5",
     "The hardest of the five difficulty levels in MATH, a set of high-school competition math problems published in 2021. "
     "Answers are checked exactly, not by a human grader."),
    (r"aime", "AIME-style problems",
     "Problems in the style of the AIME, the exam that qualifies U.S. high-school students for the national math olympiad. "
     "Every answer is a whole number from 0 to 999, so guessing almost never works."),
    (r"swe-?bench", "SWE-bench Verified",
     "Real bug reports (GitHub issues) from popular open-source Python projects, in a subset that engineers checked can be "
     "solved. The AI has to change the code so that the project's own tests pass."),
    (r"frontiermath.*4|tier.?4", "FrontierMath Tier 4",
     "The hardest tier of Epoch AI's FrontierMath: research-level problems that take professional mathematicians a long "
     "time to solve, with answers a computer can check."),
    (r"frontiermath", "FrontierMath Tiers 1–3",
     "Math problems written by mathematicians for Epoch AI, from advanced undergraduate up to early research level, with "
     "answers a computer can check. Most problems are kept private so models cannot have trained on them."),
    (r"capabilities|\beci\b", "Epoch Capabilities Index (ECI)",
     "Epoch AI combines results from many benchmarks into one score, so models can still be compared after single tests "
     "saturate. The scale has no maximum; only differences between models are meaningful."),
    (r"metr|horizon", "METR time horizon",
     "The length of software tasks, measured by how long they take human experts, that an AI agent can finish on its own "
     "with a 50% success rate. Measured by METR, a nonprofit that evaluates AI systems."),
    (r"legalbench", "LegalBench",
     "A collaboratively built set of legal reasoning tasks contributed by lawyers and legal scholars: spotting issues, "
     "recalling and applying rules, interpreting texts and more."),
    (r"bar.?exam|\bube\b|\bmbe\b", "Bar exam",
     "The licensing exam that lawyers take before they can practise. Studies test AI on its multiple-choice, essay and "
     "performance sections; results depend on how answers are graded and which human test-takers they are compared with."),
    (r"halluc.*(court|filing|case|citation)|(court|filing).*halluc", "AI-hallucinated citations in court",
     "Court decisions finding that a filing relied on citations or quotations an AI tool made up, as collected in public "
     "trackers of these cases."),
    (r"halluc", "Legal hallucination rate",
     "How often AI models state false law or cite cases that do not exist when they answer legal questions."),
]


def _gloss(*texts: str) -> tuple[str, str] | None:
    hay = " ".join(t for t in texts if t).lower()
    for rx, name, what in GLOSSARY:
        if re.search(rx, hay):
            return name, what
    return None


def news_match(s: dict) -> bool:
    text = " ".join([s.get("title") or "", s.get("summary_text") or s.get("summary") or "", " ".join(map(str, s.get("tags") or []))])
    return bool(NEWS_I.search(text) or NEWS_C.search(text))


def bars_svg(rows: list[dict], w: int = 180, h: int = 34) -> dict | None:
    """Tiny server-rendered column chart of best scores (0-100) for the glance card: one 4px-rounded column per benchmark."""
    if not rows:
        return None
    n, gap = len(rows), 4
    bw = max(4.0, (w - gap * (n - 1)) / n)
    cols = []
    for i, r in enumerate(rows):
        bh = max(1.5, (h - 2) * max(0.0, min(100.0, r["v"])) / 100)
        cols.append({"x": round(i * (bw + gap), 1), "y": round(h - bh, 1), "w": round(bw, 1), "h": round(bh, 1),
                     "solved": r["solved"], "title": f"{r['short']}: {r['value']}"})
    return {"w": w, "h": h, "cols": cols, "y90": round(h - (h - 2) * 0.9, 1)}


def _faq(bench, rows, summ, eci, metr, legal, sources) -> list[tuple[str, str]]:
    faq: list[tuple[str, str]] = [(
        "What is an AI benchmark?",
        "A fixed set of test questions or tasks with answers that can be checked, run the same way on every model so scores can be "
        "compared. A benchmark measures one kind of skill. When the best models score near 100%, the test stops telling them apart "
        "and researchers move to harder ones.")]
    if summ:
        solved = [r for r in rows if r["solved"]]
        a = (f"{summ['solved']} of the {summ['n']} general benchmarks we chart have a best score of 90% or more"
             + (": " + "; ".join(f"{r['short']} {r['value']} ({r['label']}, {r['date']})" for r in solved) if solved else "")
             + ". Near the top, a test can no longer separate the best models, and some of the remaining misses can be errors "
               "in the test itself.")
        faq.append(("Which AI benchmarks are nearly solved?", a))
        lo = summ["lowest"]
        faq.append(("Which of these benchmarks is hardest for AI right now?",
                    f"Of the benchmarks charted here, {lo['short']} has the lowest best score: {lo['value']}, set by {lo['label']} "
                    f"({lo['date']}). {lo['what'][:1].upper() + lo['what'][1:] + '.' if lo['what'] else ''}".strip()))
        nw = summ["newest"]
        faq.append(("What is the latest benchmark record?",
                    f"The newest record in the data is {nw['label']} scoring {nw['value']} on {nw['short']}, dated {nw['date']} "
                    "(records are dated by the model's release)."))
    parts = []
    if eci and eci["_g"]["rate"]:
        since = (eci.get("trend") or {}).get("from")
        parts.append("On the Epoch Capabilities Index, which combines many benchmarks, the best models have gained about "
                     + eci["_g"]["rate"].lstrip("+") + (f" since {pd.src_date(since)}" if since else "") + ".")
    if metr and metr["_g"]["double"]:
        parts.append(f"The length of tasks AI agents can finish alone (METR) {metr['_g']['double']}.")
    if parts:
        faq.append(("How fast is AI getting better overall?", " ".join(parts) + " These are measured trends, not forecasts."))
    if legal:
        ans = " ".join(str(m.get("answer") or m["_h"]["text"] or m.get("title")) for m in legal if m.get("answer") or m["_h"]["text"])
        if ans:
            faq.append(("How well does AI do on legal tasks?", ans))
    if sources:
        faq.append(("Where do these numbers come from?",
                    "From public datasets, each cited with its license under its chart: " + ", ".join(sources) + ". "
                    + (str(bench.get("notes")) if bench and bench.get("notes") else "")))
    return faq


def build(ctx) -> None:
    metrics, _, _ = si.load_metrics(si.metrics_dir(ctx))
    metrics = [si.enrich(ctx, m) for m in metrics]
    by_id = {str(m["id"]): m for m in metrics}
    bench = by_id.get("benchmarks")
    eci = by_id.get("capabilities-index")
    metr = by_id.get("metr-time-horizon") or si._find(metrics, "horizon")
    legal = [m for m in metrics if si.is_legal(m)]
    today = ctx.build_time.date()

    rows = si.bench_rows(bench, today)
    summ = si.bench_summary(rows)
    for r in rows:
        g = _gloss(r["key"], r["name"])
        r["gloss"] = g[1] if g else ""

    # glossary: only tests with data on this page
    glossary, seen = [], set()
    for r in rows:
        g = _gloss(r["key"], r["name"])
        if g and g[0] not in seen:
            seen.add(g[0]); glossary.append({"name": r["short"], "what": g[1], "href": f"#b-{r['key']}"})
    for m in [eci, metr] + legal:
        if not m:
            continue
        g = _gloss(str(m["id"]), str(m.get("title") or ""))
        name, what = (g if g else (str(m.get("title") or m["id"]), str(m.get("question") or "")))
        if name not in seen and what:
            seen.add(name); glossary.append({"name": name, "what": what, "href": f"#m-{m['id']}"})

    # benchmark news from our own archive
    stories = ctx.stories
    hits = [s for s in stories if news_match(s)]
    y_cut = (today.toordinal() - 364)
    year = [s for s in hits if pd.d_parse(s["day"]).toordinal() >= y_cut]
    news = {"total": len(hits), "year": len(year),
            "year_good_pct": pd.pct(sum(1 for s in year if s["side"] == "good"), len(year)),
            "recent": hits[:12]}

    sources = sorted({f"{m['_src'].get('name')} ({m['_src'].get('license')})" for m in [bench, eci, metr] + legal
                      if m and m["_src"].get("name")})
    faq = _faq(bench, rows, summ, eci, metr, legal, sources)

    page_url = ctx.abs_url(ctx.u(PATH))
    if summ:
        nw = summ["newest"]
        description = (f"Best AI scores on hard benchmarks, test by test: {summ['solved']} of {summ['n']} are above 90%. Newest "
                       f"record: {nw['label']}, {nw['value']} on {nw['short']}. Charts with sources, plus legal AI benchmarks.")
    else:
        description = "Best AI scores on hard benchmarks, test by test, with sources, plus legal AI benchmarks and benchmark news."
    webpage = {"@type": "WebPage", "@id": page_url, "url": page_url, "name": TITLE, "description": description,
               "isPartOf": {"@id": f"{ctx.site_url}/#website"}, "dateModified": ctx.iso(ctx.build_time),
               "about": [{"@type": "Thing", "name": "AI benchmarks"}, {"@type": "Thing", "name": "Artificial intelligence evaluation"}]}
    datasets = [si.dataset_ld(ctx, m, page_url) for m in [bench, eci, metr] + legal if m]
    faq_ld = {"@type": "FAQPage", "@id": page_url + "#faq",
              "mainEntity": [{"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": a}} for q, a in faq]}
    jsonld = ctx.ld(ctx.org_ld(), webpage, *datasets, faq_ld,
                    ctx.breadcrumbs_ld([("Home", "/"), ("Data", "/data/"), ("Benchmarks", PATH)]))

    ctx.render(
        "benchmarks.html", PATH, title=TITLE, description=description,
        og_image=ctx.abs_url(ctx.u("/static/img/og-default.png")), jsonld=jsonld,
        bench=bench, rows=rows, summ=summ, eci=eci, metr=metr, legal=legal, glossary=glossary, news=news, faq=faq,
        today=today.isoformat(), src_date=pd.src_date, signed=pd.signed,
        charts_css_v=ctx.asset_hash(ctx.web / "static/css/charts.css"),
        charts_js_v=ctx.asset_hash(ctx.web / "static/js/charts.js"),
    )
    ctx.sitemap.append((PATH, ctx.build_time, "weekly"))
    line = f"- [AI benchmarks]({page_url}): best AI scores on hard tests (GPQA, MATH, AIME-style, SWE-bench, FrontierMath), test by test"
    if summ:
        line += f"; {summ['solved']} of {summ['n']} above 90%, newest record {summ['newest']['label']} {summ['newest']['value']} on {summ['newest']['short']}"
    ctx.llms.append(line + (f"; plus {len(legal)} legal AI datasets" if legal else "") + "; sources and licenses cited.")

    if summ:
        ctx.home["bench"] = {**summ, "url": ctx.u(PATH), "bars": bars_svg(rows)}
