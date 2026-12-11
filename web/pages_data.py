"""/data/ — "Good AI vs Bad AI, by the numbers".

Hook: web/build.py calls build(ctx) after the story, category, topic, archive and side pages,
before the home page, sitemap and llms.txt. Everything here reads ctx.outlook (also written to
/data/outlook.json), so the page, the JSON and the side switch always agree.

The helpers at the top (buckets, spark, fmt_num, split rows) are shared with web/pages_si.py.
"""
from __future__ import annotations

import math
from datetime import date, datetime, timedelta

# key, tab label, days (None = everything), bucket unit — mirrored by the page script in data.html
RANGES = [("7d", "7d", 7, "day"), ("30d", "30d", 30, "day"), ("60d", "60d", 60, "day"),
          ("6m", "6m", 182, "week"), ("1y", "1y", 365, "week"), ("5y", "5y", 1826, "month"),
          ("all", "All", None, "month")]
RANGE_NAMES = {"7d": "Last 7 days", "30d": "Last 30 days", "60d": "Last 60 days", "6m": "Last 6 months",
               "1y": "Last year", "5y": "Last 5 years", "all": "All time"}
DEFAULT_RANGE = "1y"
CAL_BINS = [-25, -12, -4, 4, 12, 25]   # daily average outlook score → 7 classes (mirrored in charts.js)
MON = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


# --------------------------------------------------------------------------- small shared helpers

def pct(a: float, n: float, nd: int = 1) -> float | None:
    return round(100 * a / n, nd) if n else None


def d_parse(s: str) -> date:
    return datetime.strptime(s[:10], "%Y-%m-%d").date()


def d_fmt(d: date, style: str = "long") -> str:
    if style == "month":
        return f"{MON[d.month - 1]} {d.year}"
    if style == "short":
        return f"{MON[d.month - 1]} {d.day}"
    if style == "wd":
        return f"{d.strftime('%a')}, {MON[d.month - 1]} {d.day}, {d.year}"
    return f"{MON[d.month - 1]} {d.day}, {d.year}"


def src_date(s) -> str:
    """A source date as precise as it was given: 2024 / Mar 2024 / Mar 5, 2024."""
    s = str(s or "")
    try:
        if len(s) == 4:
            return s
        if len(s) == 7:
            return d_fmt(date(int(s[:4]), int(s[5:7]), 1), "month")
        return d_fmt(d_parse(s))
    except ValueError:
        return s


def num(v: float, dp: int = 0) -> str:
    return f"{v:,.{dp}f}"


def signed(v: float | None, dp: int = 1) -> str:
    if v is None:
        return "–"
    return ("+" if v > 0 else "−" if v < 0 else "±") + f"{abs(v):,.{dp}f}"


def sig(v: float, n: int = 3) -> float:
    if not v:
        return 0.0
    return round(v, -int(math.floor(math.log10(abs(v)))) + (n - 1))


def _trim(v: float) -> str:
    s = f"{v:,.2f}".rstrip("0").rstrip(".")
    return s


def compact(v: float) -> str:
    a = abs(v)
    for k, suf in ((1e12, "T"), (1e9, "B"), (1e6, "M"), (1e3, "K")):
        if a >= k:
            return _trim(sig(v / k, 3)) + suf
    return _trim(sig(v, 3))


_SUP = str.maketrans("0123456789-", "⁰¹²³⁴⁵⁶⁷⁸⁹⁻")


def sci(v: float) -> str:
    e = math.floor(math.log10(abs(v)))
    m = sig(v / 10 ** e, 2)
    if abs(m) >= 10:
        m, e = m / 10, e + 1
    return f"{_trim(m)}×10{str(e).translate(_SUP)}"


def fmt_num(fmt: str | None, v) -> str:
    """Python twin of AIFC.fmt in charts.js (sci | pct | usd | hours | int | float)."""
    if v is None or isinstance(v, str):
        return v or "–"
    try:
        v = float(v)
    except (TypeError, ValueError):
        return "–"
    if math.isnan(v) or math.isinf(v):
        return "–"
    a = abs(v)
    if fmt == "sci":
        return sci(v) if a and (a < 0.01 or a >= 1e4) else _trim(sig(v, 3))
    if fmt == "pct":
        return f"{sig(v, 3):,.1f}".rstrip("0").rstrip(".") + "%"
    if fmt == "usd":
        sign = "-$" if v < 0 else "$"
        if a >= 1e3:
            return sign + compact(a)
        if a >= 1:
            return sign + _trim(sig(a, 3))
        return sign + (f"{sig(a, 2):.10f}".rstrip("0").rstrip(".") if a >= 1e-4 else sci(a))
    if fmt == "hours":
        if a < 1 / 60:
            return f"{sig(v * 3600, 2):,.0f} s"
        if a < 1:
            return f"{sig(v * 60, 2):,.0f} min"
        return f"{sig(v, 3):,.1f}".rstrip("0").rstrip(".") + " h"
    if fmt == "int":
        return compact(v) if a >= 1e6 else f"{round(v):,}"
    return compact(v) if a >= 1e6 else (sci(v) if a and a < 0.01 else _trim(sig(v, 3)))


def spark(values: list, w: int = 120, h: int = 28, lo: float | None = None, hi: float | None = None,
          log: bool = False, ts: list | None = None) -> dict | None:
    """Pre-computed sparkline for server-rendered SVG: {w, h, d, cx, cy}. None values break the line.
    ts (optional, same length): x positions in any numeric unit (e.g. date ordinals) instead of even spacing."""
    vals = [None if v is None else (math.log10(v) if log and v > 0 else (None if log else float(v))) for v in values]
    ok = [v for v in vals if v is not None]
    if len(ok) < 2:
        return None
    lo = min(ok) if lo is None else (math.log10(lo) if log else lo)
    hi = max(ok) if hi is None else (math.log10(hi) if log else hi)
    if hi == lo:
        hi = lo + 1
    n = len(vals)
    if ts and len(ts) == n and ts[-1] != ts[0]:
        xs = lambda i: 2 + (ts[i] - ts[0]) * (w - 6) / (ts[-1] - ts[0])  # noqa: E731
    else:
        xs = lambda i: 2 + i * (w - 6) / max(1, n - 1)  # noqa: E731
    ys = lambda v: h - 3 - (v - lo) / (hi - lo) * (h - 6)  # noqa: E731
    d, pen = [], False
    for i, v in enumerate(vals):
        if v is None:
            pen = False
            continue
        d.append(f"{'L' if pen else 'M'}{xs(i):.1f},{ys(v):.1f}")
        pen = True
    li = max(i for i, v in enumerate(vals) if v is not None)
    return {"w": w, "h": h, "d": "".join(d), "cx": round(xs(li), 1), "cy": round(ys(vals[li]), 1)}


def daily_rows(outlook: dict) -> list[tuple[date, int, int, int]]:
    return [(d_parse(r[0]), int(r[1]), int(r[2]), int(r[3])) for r in outlook.get("daily") or []]


def rolling_weeks(rows: list, weeks: int) -> list[tuple[int, int, int]]:
    """(good, bad, score_sum) for `weeks` rolling 7-day windows ending on the latest day, oldest first."""
    out = []
    for k in range(weeks - 1, -1, -1):
        chunk = rows[max(0, len(rows) - 7 * (k + 1)): len(rows) - 7 * k] if len(rows) - 7 * k > 0 else []
        out.append((sum(r[1] for r in chunk), sum(r[2] for r in chunk), sum(r[3] for r in chunk)))
    return out


def buckets(rows: list, start: date, end: date, unit: str) -> list[dict]:
    """Aggregate daily rows into day / week (Monday start) / month buckets over [start, end].
    Same rules as bucketsFor() in data.html, so the server table matches the chart."""
    by_day = {r[0]: r for r in rows}
    out: list[dict] = []
    d = start
    while d <= end:
        if unit == "day":
            b0, b1 = d, d
        elif unit == "week":
            b0 = d - timedelta(days=d.weekday())
            b1 = b0 + timedelta(days=6)
        else:
            b0 = d.replace(day=1)
            b1 = (b0.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
        lo, hi = max(b0, start), min(b1, end)
        g = b = s = 0
        x = lo
        while x <= hi:
            r = by_day.get(x)
            if r:
                g, b, s = g + r[1], b + r[2], s + r[3]
            x += timedelta(days=1)
        label = (d_fmt(b0, "wd") if unit == "day" else f"Week of {d_fmt(b0)}" if unit == "week" else d_fmt(b0, "month"))
        out.append({"label": label, "start": lo.isoformat(), "end": hi.isoformat(), "good": g, "bad": b,
                    "total": g + b, "good_pct": pct(g, g + b), "partial": unit != "day" and (lo > b0 or hi < b1)})
        d = hi + timedelta(days=1)
    return out


def range_bounds(rows: list, key: str) -> tuple[date, date, str]:
    days = next(r[2] for r in RANGES if r[0] == key)
    unit = next(r[3] for r in RANGES if r[0] == key)
    end = rows[-1][0]
    start = rows[0][0] if days is None else max(rows[0][0], end - timedelta(days=days - 1))
    return start, end, unit


def tip_json(title: str, rows: list, text: str = "", foot: str = "") -> str:
    import json
    return json.dumps({"title": title, "rows": rows, "text": text, "foot": foot}, ensure_ascii=False)


def split_row(x: dict, ref30: bool = True) -> dict:
    """One row of the server-rendered diverging split bar (bad share left, good share right)."""
    n = x.get("total") or 0
    gp, bp = x.get("good_pct") or 0, x.get("bad_pct") or 0
    d30 = x.get("d30") if ref30 else None
    mark = d30["bad_pct"] if d30 and (d30.get("total") or 0) >= 5 else None
    row = dict(x)
    row.update({
        "gp": gp, "bp": bp, "n": n, "mark": mark,
        "tip_good": tip_json(f"{x['name']}: Good AI", [["var(--viz-good)", f"{gp:g}%", f"{x['good']:,} of {n:,} stories", "rect"]],
                             foot="Click for the Good AI stories"),
        "tip_bad": tip_json(f"{x['name']}: Bad AI", [["var(--viz-bad)", f"{bp:g}%", f"{x['bad']:,} of {n:,} stories", "rect"]],
                            foot="Click for the Bad AI stories"),
    })
    return row


# --------------------------------------------------------------------------- the page

def _faq(o: dict, win: dict, cats: list, dense_from: str | None, strong: float | None = None) -> list[tuple[str, str]]:
    t, w30, w7, w1y = o["total"], win.get("30d"), win.get("7d"), win.get("1y")
    first, latest = d_fmt(d_parse(o["first_day"])), d_fmt(d_parse(o["latest_day"]))
    lean = "mostly good" if (t["good_pct"] or 0) >= 50 else "mostly bad"
    a1 = (f"By our count it is {lean}. Of {t['total']:,} AI news stories we summarized between {first} and {latest}, "
          f"{t['good_pct']}% point toward a better AI future (Good AI) and {t['bad_pct']}% toward a worse one (Bad AI).")
    if w30 and w30["total"]:
        a1 += f" In the last 30 days the split is {w30['good_pct']}% good to {w30['bad_pct']}% bad (n = {w30['total']:,})."
    if t["avg_score"] is not None:
        a1 += f" The average story scores {signed(t['avg_score'])} on our −100 to +100 scale"
        a1 += (f", and {strong}% of stories score beyond ±50" + ("; most lean only mildly one way." if strong < 50 else ".")
               if strong is not None else ".")
    m = o.get("method") or {}
    a2 = ("An AI model reads each story and scores it from −100 (strongly toward a bad AI future) to +100 (strongly toward a good one), "
          "with a one-line reason that is shown on the story page. A score of 0 or more counts as Good AI; below 0 counts as Bad AI. "
          "Until that AI pass has run on a story, a fixed rule (weighted keywords plus a lean for each field) gives it a provisional score. "
          f"Right now {m.get('ai', 0):,} stories carry an AI score and {m.get('rules', 0):,} a rule-based one; the rule-based ones are replaced as the AI pass catches up.")
    parts = []
    for w in (w7, win.get("30d"), w1y):
        if w and w["total"] and w.get("prev_good_pct") is not None:
            parts.append(f"{w['label'].lower()}: {w['good_pct']}% good, {signed(w['delta'])} points vs the period before ({w['prev_good_pct']}%)")
    a3 = ("Compared with the period before each window — " + "; ".join(parts) + ". "
          if parts else "We do not have enough earlier stories to compare yet. ")
    a3 += "Small windows move a lot with the news cycle, so check the n counts on each tile."
    big = [c for c in cats if (c.get("total") or 0) >= 20]
    worst = sorted(big, key=lambda c: -(c["bad_pct"] or 0))[:3]
    best = sorted(big, key=lambda c: (c["bad_pct"] or 0))[:3]
    a4 = ("The fields with the largest Bad AI share are " + ", ".join(f"{c['name']} ({c['bad_pct']}% bad, n = {c['total']:,})" for c in worst)
          + ". The most positive are " + ", ".join(f"{c['name']} ({c['good_pct']}% good)" for c in best) + ".") if big else ""
    faq = [("Is AI news mostly good or bad?", a1), ("How are stories sorted into Good AI and Bad AI?", a2),
           ("Is AI news getting better or worse?", a3)]
    if a4:
        faq.append(("Which fields of AI news are the most negative?", a4))
    if dense_from:
        faq.append(("Why do older periods look thin?",
                    f"We are still adding older stories. Coverage is dense from {dense_from} on; earlier months have far fewer stories, "
                    "so read their percentages with the n counts in the tooltips and tables."))
    faq.append(("Can I download the data?",
                "Yes. Every number on this page comes from one JSON file, /data/outlook.json, rebuilt with the site three times a day: "
                "daily good and bad counts, the windows, fields, topics and the notable-story timeline."))
    return faq


def _bench(ctx) -> tuple[dict | None, list, dict | None]:
    """Benchmarks block for /data/: (metric, rows, summary) from data/metrics/benchmarks.json, or (None, [], None)."""
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location("aif_pages_si_lib_d", Path(__file__).with_name("pages_si.py"))
    si = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(si)
    metrics, _, _ = si.load_metrics(si.metrics_dir(ctx))
    m = next((x for x in metrics if x.get("id") == "benchmarks"), None)
    if not m:
        return None, [], None
    si.enrich(ctx, m)
    rows = si.bench_rows(m, ctx.build_time.date())
    return m, rows, si.bench_summary(rows)


def build(ctx) -> None:
    o = ctx.outlook
    if not o or not o.get("daily"):
        return
    rows = daily_rows(o)
    win = {w["key"]: w for w in o["windows"]}
    end = rows[-1][0]

    # default range table (the chart redraws it for other ranges)
    s0, s1, unit = range_bounds(rows, DEFAULT_RANGE)
    trend_rows = buckets(rows, s0, s1, unit)
    rg, rb = sum(b["good"] for b in trend_rows), sum(b["bad"] for b in trend_rows)
    range_sum = {"good": rg, "bad": rb, "total": rg + rb, "good_pct": pct(rg, rg + rb), "bad_pct": pct(rb, rg + rb), "unit": unit}

    # best / worst weeks of the last year with a usable sample
    wk = [b for b in buckets(rows, max(rows[0][0], end - timedelta(days=364)), end, "week") if b["total"] >= 15 and not b["partial"]]
    best_wk = max(wk, key=lambda b: b["good_pct"]) if wk else None
    worst_wk = min(wk, key=lambda b: b["good_pct"]) if wk else None

    # calendar fallback: month summary of the last 365 days
    cal_start = max(rows[0][0], end - timedelta(days=364))
    cal_days = [r for r in rows if r[0] >= cal_start]
    cal_months = []
    for b in buckets(rows, cal_start, end, "month"):
        ds = [r for r in cal_days if b["start"] <= r[0].isoformat() <= b["end"]]
        n = sum(r[1] + r[2] for r in ds)
        cal_months.append({**b, "days": sum(1 for r in ds if r[1] + r[2]), "avg": round(sum(r[3] for r in ds) / n, 1) if n else None})
    cal_n = sum(r[1] + r[2] for r in cal_days)
    cal_avg = round(sum(r[3] for r in cal_days) / cal_n, 1) if cal_n else None
    day_avgs = [(r[0], r[3] / (r[1] + r[2]), r[1] + r[2]) for r in cal_days if r[1] + r[2] >= 5]
    cal_best = max(day_avgs, key=lambda x: x[1]) if day_avgs else None
    cal_worst = min(day_avgs, key=lambda x: x[1]) if day_avgs else None

    cats = [split_row(c) for c in sorted(o.get("categories") or [], key=lambda c: -(c["bad_pct"] or 0))]
    topics = [split_row(t, ref30=False) for t in sorted(o.get("topics") or [], key=lambda t: -(t["bad_pct"] or 0))]

    # notable: server list for no-JS + crawlers (most important of the last year), slim payload for the swarm
    notable = o.get("notable") or []
    cutoff = (end - timedelta(days=364)).isoformat()
    top_notable = sorted([x for x in notable if x["d"] >= cutoff], key=lambda x: (-x["imp"], x["d"]))[:12]
    top_notable.sort(key=lambda x: x["d"], reverse=True)
    cat_short = {c["slug"]: c["short"] for c in ctx.cats}

    months: dict[str, int] = {}
    for r in rows:
        months[r[0].strftime("%Y-%m")] = months.get(r[0].strftime("%Y-%m"), 0) + r[1] + r[2]
    dense = next((m for m in sorted(months) if months[m] >= 100), None)
    first_m = min(months) if months else None
    dense_from = d_fmt(date(int(dense[:4]), int(dense[5:]), 1), "month") if dense and dense != first_m else None

    payload = {
        "d0": rows[0][0].isoformat(), "end": end.isoformat(),
        "g": [r[1] for r in rows], "b": [r[2] for r in rows], "s": [r[3] for r in rows],
        "ranges": [[k, lab, days, u] for k, lab, days, u in RANGES], "names": RANGE_NAMES, "def": DEFAULT_RANGE,
        "bins": CAL_BINS, "base": ctx.u(""),
        "notable": [[x["d"], 1 if x["side"] == "bad" else 0, x["score"], x["imp"], cat_short.get(x["c"], x["c"]),
                     ctx.plain(x["t"], 140), x["u"], ctx.plain(x.get("why") or "", 150)] for x in notable],
    }

    scores = [s["outlook"]["score"] for s in ctx.stories]
    strong = pct(sum(1 for x in scores if abs(x) > 50), len(scores))
    faq = _faq(o, win, o.get("categories") or [], dense_from, strong)
    t = o["total"]
    title = "Good AI vs Bad AI, by the numbers"
    w30 = win.get("30d") or {}
    description = (f"Is AI news mostly good or bad? Of {t['total']:,} AI stories since {d_fmt(d_parse(o['first_day']), 'month')}, "
                   f"{t['good_pct']}% point to a better future, {t['bad_pct']}% to a worse one"
                   + (f"; last 30 days: {w30['good_pct']}% good" if w30.get("total") else "") + ". Interactive charts.")
    page_url = ctx.abs_url(ctx.u("/data/"))
    dataset = {
        "@type": "Dataset", "@id": page_url + "#dataset", "name": "AIForcasts Good AI vs Bad AI outlook data",
        "description": ("Daily counts of AI news stories sorted into Good AI (points toward a better AI future) and Bad AI "
                        "(points toward a worse one), with outlook scores from −100 to +100, rolling windows, splits by field "
                        "and topic, and a timeline of notable stories. Rebuilt three times a day."),
        "url": page_url, "creator": {"@id": f"{ctx.site_url}/#org"}, "publisher": {"@id": f"{ctx.site_url}/#org"},
        "isAccessibleForFree": True, "dateModified": o["generated"],
        "temporalCoverage": f"{o['first_day']}/{o['latest_day']}",
        "keywords": ["AI news", "artificial intelligence", "sentiment", "AI risk", "AI benefits", "Good AI", "Bad AI"],
        "variableMeasured": ["Good AI stories per day", "Bad AI stories per day", "Sum of outlook scores per day",
                             "Good AI share by window", "Good AI share by field", "Good AI share by topic"],
        "distribution": [{"@type": "DataDownload", "encodingFormat": "application/json",
                          "contentUrl": ctx.abs_url(ctx.u("/data/outlook.json"))}],
    }
    faq_ld = {"@type": "FAQPage", "@id": page_url + "#faq",
              "mainEntity": [{"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": a}} for q, a in faq]}
    webpage = {"@type": "WebPage", "@id": page_url, "url": page_url, "name": title, "description": description,
               "isPartOf": {"@id": f"{ctx.site_url}/#website"}, "dateModified": o["generated"],
               "about": {"@id": page_url + "#dataset"}}
    jsonld = ctx.ld(ctx.org_ld(), webpage, dataset, faq_ld, ctx.breadcrumbs_ld([("Home", "/"), ("Data", "/data/")]))

    bench, bench_rows, bench_summ = _bench(ctx)
    ctx.render(
        "data.html", "/data/", title=title, description=description,
        og_image=ctx.abs_url(ctx.u("/static/img/og-default.png")), jsonld=jsonld,
        o=o, win=win, windows=o["windows"], total=t, trend_rows=trend_rows, range_sum=range_sum, default_range=DEFAULT_RANGE,
        range_name=RANGE_NAMES[DEFAULT_RANGE], ranges=RANGES, best_wk=best_wk, worst_wk=worst_wk,
        cal_months=cal_months, cal_n=cal_n, cal_avg=cal_avg, cal_best=cal_best, cal_worst=cal_worst, cal_start=cal_start,
        cats=cats, topics=topics, top_notable=top_notable, cat_short=cat_short, faq=faq, payload=payload,
        d_fmt=d_fmt, d_parse=d_parse, signed=signed, dense_from=dense_from, src_date=src_date,
        bench=bench, bench_rows=bench_rows, bench_summ=bench_summ,
        charts_css_v=ctx.asset_hash(ctx.web / "static/css/charts.css"),
        charts_js_v=ctx.asset_hash(ctx.web / "static/js/charts.js"),
    )
    ctx.sitemap.append(("/data/", ctx.build_time, "daily"))
    ctx.llms.append(
        f"- [Good AI vs Bad AI, by the numbers]({page_url}): interactive charts of the good/bad split of AI news by week, "
        f"day, field, topic and notable story. All time {t['good_pct']}% good / {t['bad_pct']}% bad (n = {t['total']:,})"
        + (f"; last 30 days {w30['good_pct']}% good (n = {w30['total']:,})" if w30.get("total") else "") + ".")
