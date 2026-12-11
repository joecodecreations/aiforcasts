"""/superintelligence/ — "Superintelligence watch: how fast is AI growing?" — and the home "AI at a glance" strip.

Hook: web/build.py calls build(ctx) (after pages_data.build, before the home page).

Inputs:
  * data/metrics/*.json  (one file per metric + index.json + milestones.json; contract in the module docstring of
    whoever writes them). Override the folder with AIF_METRICS_DIR (tests / fixtures). Any of them may be missing:
    missing or malformed files are skipped and their charts, tiles and FAQ answers are left out.
  * ctx.stories / ctx.outlook for "superintelligence in the news" and the glance strip.

Outputs: /superintelligence/, /data/metrics/<file>.json (copied as-is), ctx.home (glance), ctx.sitemap, ctx.llms.
No number on the page is made up here: every figure is read from a metric file or counted from the stories.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import sys
from datetime import date, timedelta
from pathlib import Path

_spec = importlib.util.spec_from_file_location("aif_pages_data_lib", Path(__file__).with_name("pages_data.py"))
pd = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pd)

PATH = "/superintelligence/"
TITLE = "Superintelligence watch: how fast is AI growing?"

# Stories that talk about the road to superintelligence: title, tags or summary.
SI_TEXT = re.compile(
    r"\b(?:agi|artificial general intelligence|super-?intelligen\w*|intelligence explosion|"
    r"recursive(?:ly)?[\s-]+self[\s-]?improv\w*|self[\s-]improving (?:ai|models?|systems?|agents?)|"
    r"(?:ai|value|model|super)[\s-]?alignment|misalign(?:ed|ment)|alignment (?:research|problem|team|tax|faking|failures?))\b",
    re.I)
SI_ACRONYM = re.compile(r"\bASI\b")
SI_TAGS = {"agi", "asi", "superintelligence", "artificial-general-intelligence", "alignment", "ai-alignment",
           "superalignment", "recursive-self-improvement", "intelligence-explosion"}


def si_match(s: dict, slug=lambda t: re.sub(r"[^a-z0-9]+", "-", str(t).lower()).strip("-")) -> bool:
    tags = s.get("tags") or []
    if any(slug(t) in SI_TAGS for t in tags):
        return True
    text = " ".join([s.get("title") or "", s.get("summary_text") or s.get("summary") or "", " ".join(map(str, tags))])
    return bool(SI_TEXT.search(text) or SI_ACRONYM.search(text))


# --------------------------------------------------------------------------- metric files

def metrics_dir(ctx) -> Path:
    env = os.environ.get("AIF_METRICS_DIR")
    return Path(env) if env else Path(ctx.data) / "metrics"


def _num(v) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f and f not in (float("inf"), float("-inf")) else None


def _clean_points(pts, log: bool) -> list[dict]:
    out = []
    for p in pts or []:
        if not isinstance(p, dict) or not p.get("d"):
            continue
        v = _num(p.get("v"))
        if v is None or (log and v <= 0):
            continue
        out.append({**p, "v": v, "d": str(p["d"])})
    return sorted(out, key=lambda p: p["d"])


def load_metrics(mdir: Path) -> tuple[list[dict], list[dict], list[Path]]:
    """-> (metrics in display order, milestones, files to publish). Never raises on bad input."""
    if not mdir.is_dir():
        return [], [], []
    raw: dict[str, tuple[Path, object]] = {}
    for f in sorted(mdir.glob("*.json")):
        try:
            raw[f.name] = (f, json.loads(f.read_text(encoding="utf-8")))
        except (OSError, ValueError) as e:
            print(f"pages_si: skipping {f.name}: {e}", file=sys.stderr)
    index = raw.pop("index.json", (None, None))
    mil = raw.pop("milestones.json", (None, None))
    publish = [x[0] for x in (index, mil) if x[0]]
    metrics: dict[str, dict] = {}
    for name, (f, m) in raw.items():
        if not isinstance(m, dict) or not m.get("id"):
            continue
        log = m.get("scale") == "log"
        m = dict(m)
        m["points"] = _clean_points(m.get("points"), log)
        m["series"] = [{**s, "points": _clean_points(s.get("points"), log)} for s in (m.get("series") or []) if isinstance(s, dict)]
        m["series"] = [s for s in m["series"] if s["points"]]
        if not m["points"] and not m["series"]:
            continue
        m["_file"] = name
        metrics[str(m["id"])] = m
        publish.append(f)
    idx = index[1] if isinstance(index[1], list) else []
    order = [str(x.get("id")) for x in idx if isinstance(x, dict)]
    by_index = {str(x.get("id")): x for x in idx if isinstance(x, dict)}
    for i, m in metrics.items():
        ix = by_index.get(i) or {}
        for k in ("title", "question", "headline"):
            if not m.get(k) and ix.get(k):
                m[k] = ix[k]
    ordered = [metrics[i] for i in order if i in metrics] + [metrics[i] for i in sorted(metrics) if i not in order]
    milestones = []
    for x in mil[1] if isinstance(mil[1], list) else []:
        if isinstance(x, dict) and x.get("d") and x.get("title"):
            milestones.append(x)
    milestones.sort(key=lambda x: str(x["d"]))
    return ordered, milestones, publish


def _mult(x: float) -> str:
    return f"{x:,.0f}" if x >= 10 else f"{x:.1f}".rstrip("0").rstrip(".")


def growth(m: dict) -> dict:
    """Plain-English growth from the file's own fitted trend: {rate, double, primary, chip, sentence}.
    per_year is a multiplier on log metrics (below 1 = falling) and units per year on linear ones."""
    t = m.get("trend") or {}
    py, dm = _num(t.get("per_year")), _num(t.get("doubling_months"))
    method = str(t.get("method") or "").lower()
    multiplicative = m.get("scale") == "log" or bool(re.search(r"\blog\b|log-linear|exponential", method))
    key = str(m.get("id", "")).lower()
    cheaper = m.get("format") == "usd" or "price" in key
    rate = double = None
    if py is not None and py > 0 and multiplicative:
        if py >= 1:
            rate = f"×{_mult(py)} per year"
        else:
            rate = f"{_mult(1 / py)}× {'cheaper' if cheaper else 'smaller'} per year"
    elif py is not None and not multiplicative:
        unit = str(m.get("unit") or "").strip()
        rate = f"{'+' if py >= 0 else '−'}{pd.fmt_num(m.get('format'), abs(py))}{' ' + unit + ' points' if unit and len(unit) <= 6 else ''} per year"
    if dm is not None and dm != 0:
        falling = dm < 0 or (py is not None and multiplicative and py < 1)
        double = f"{'halves' if falling else 'doubles'} every {abs(dm):.1f}".rstrip("0").rstrip(".") + " months"
    primary = double if (("horizon" in key or "metr" in key) and double) else (rate or double)
    hv = str((m.get("headline") or {}).get("value") or "").lower()
    chip = rate if "month" in hv else (double if multiplicative else None)
    bits = [b for b in (rate, double) if b]
    r2 = _num(t.get("r2"))
    span = f"{pd.src_date(t['from'])}–{pd.src_date(t['to'])}" if t.get("from") and t.get("to") else ""
    sentence = ""
    if bits:
        sentence = ("Fitted trend" + (f" ({span})" if span else "") + ": " + ", ".join(bits)
                    + (f", R² = {r2:.2f}" if r2 is not None else "") + ".")
    return {"rate": rate, "double": double, "primary": primary, "chip": chip, "sentence": sentence}


def _spark_points(m: dict) -> tuple[list[float], list[float]]:
    """The record envelope (running max, or running min for falling series) over time: (times, values)."""
    pts = m["points"] or (m["series"][0]["points"] if m["series"] else [])
    py = _num((m.get("trend") or {}).get("per_year"))
    falling = py is not None and m.get("scale") == "log" and py < 1
    ts, vs, best = [], [], None
    for p in pts:
        try:
            t = pd.d_parse(p["d"] + ("-01-01" if len(p["d"]) == 4 else "-01" if len(p["d"]) == 7 else "")).toordinal()
        except ValueError:
            continue
        if best is None or (p["v"] < best if falling else p["v"] > best):
            best = p["v"]
            ts.append(t)
            vs.append(best)
    return ts, vs


def _headline(m: dict) -> dict:
    h = m.get("headline") if isinstance(m.get("headline"), dict) else {}
    val = h.get("value")
    if val is not None and not isinstance(val, str):
        val = pd.fmt_num(m.get("format"), val)
    latest = h.get("latest") if isinstance(h.get("latest"), dict) else None
    if val is None:   # fall back to the newest top value in the data itself
        src = [p for p in m["points"] if p.get("frontier")] or m["points"] or (m["series"][0]["points"] if m["series"] else [])
        if src:
            p = src[-1]
            val = pd.fmt_num(m.get("format"), p["v"])
            latest = latest or {"label": p.get("label"), "v": p["v"], "d": p["d"]}
    lt = ""
    unit = str(m.get("unit") or "")
    unit = f" {unit}" if unit and m.get("format") in ("sci", "int", "float") and unit != "%" else ""
    if latest and latest.get("v") is not None:
        lt = (f"{latest.get('label')}: " if latest.get("label") else "") + pd.fmt_num(m.get("format"), latest["v"]) + unit \
             + (f" ({pd.src_date(latest['d'])})" if latest.get("d") else "")
    return {"value": val or "–", "text": h.get("text") or "", "latest": lt}


def _eta_cards(m: dict) -> list[dict]:
    out = []
    for x in m.get("milestones") or []:
        if not isinstance(x, dict) or not x.get("label"):
            continue
        eta = str(x.get("eta") or "")
        try:
            when = pd.d_fmt(date(int(eta[:4]), int(eta[5:7]) if len(eta) >= 7 else 1, 1), "month") if len(eta) >= 7 else eta[:4]
        except ValueError:
            when = eta
        out.append({"label": x["label"], "v": pd.fmt_num(m.get("format"), x.get("v")) if x.get("v") is not None else "",
                    "when": when or "Not reached on this trend", "note": x.get("note") or ""})
    return out


def _table(m: dict) -> tuple[list[str], list[list[str]], str]:
    """Server-rendered data table (frontier rows only when the file flags a frontier; the JSON has everything)."""
    f = m.get("format")
    unit = m.get("unit") or "Value"
    if m["series"]:
        rows = [[s.get("name") or s.get("key") or "", pd.src_date(p["d"]), p.get("label") or "", p.get("org") or "", pd.fmt_num(f, p["v"])]
                for s in m["series"] for p in s["points"]]
        return ["Series", "Date", "Model / system", "Organization", unit], rows, ""
    fr = [p for p in m["points"] if p.get("frontier")]
    pts = fr or m["points"]
    note = f"Frontier rows only ({len(fr)} of {len(m['points'])}); the JSON file has every point." if fr and len(fr) < len(m["points"]) else ""
    rows = [[pd.src_date(p["d"]), p.get("label") or "", p.get("org") or "", pd.fmt_num(f, p["v"])] for p in pts]
    return ["Date", "Model / system", "Organization", unit], rows, note


def is_legal(m: dict) -> bool:
    """legal-*.json files belong on /benchmarks/, not on this page."""
    return str(m.get("id", "")).lower().startswith("legal") or str(m.get("_file", "")).lower().startswith("legal-")


LOWER_BETTER = re.compile(r"hallucinat|error|wrong|fail|mistake|price|cost", re.I)


def lower_is_better(m: dict) -> bool:
    """A file can say so ("better": "lower"); otherwise error-like measures (hallucination, error, failure, price) are."""
    b = str(m.get("better") or "").lower()
    if b in ("lower", "higher"):
        return b == "lower"
    return bool(LOWER_BETTER.search(f"{m.get('axis_label') or ''} {m.get('unit') or ''}"))


def _nice0(hi: float, n: int = 4) -> list[float]:
    """0 .. a round number at or above hi, in about n even steps."""
    import math
    if hi <= 0:
        return [0, 1]
    raw = hi / n
    mag = 10 ** math.floor(math.log10(raw))
    step = next(k * mag for k in (1, 2, 2.5, 5, 10) if k * mag >= raw)
    return [round(i * step, 10) for i in range(int(math.ceil(hi / step - 1e-9)) + 1)]


def chart_kind(m: dict) -> str:
    """'bars' when the points are a comparison rather than a time series: fewer than 3 distinct dates, or one date
    holding most of the points. Series files stay time charts."""
    pts = m["points"]
    if m["series"] or len(pts) < 2:
        return "time"
    days: dict[str, int] = {}
    for p in pts:
        days[p["d"]] = days.get(p["d"], 0) + 1
    return "bars" if len(days) < 3 or max(days.values()) > len(pts) / 2 else "time"


def bar_chart(m: dict) -> dict:
    """Server-rendered horizontal bars: ranked best first, grouped by study (point 'study'/'group' field) or, when the
    points come from several dates, by date. The headline's named model is highlighted. Widths are % of the axis max."""
    f, pts = m.get("format"), m["points"]
    lower = lower_is_better(m)
    hi = max(p["v"] for p in pts)
    if f == "pct" and hi <= 100:
        ticks = [0, 25, 50, 75, 100]
    else:
        ticks = _nice0(hi)
    top = ticks[-1] or 1
    hl = ((m.get("headline") or {}).get("latest") or {}) if isinstance(m.get("headline"), dict) else {}
    key = "study" if any(p.get("study") for p in pts) else "group" if any(p.get("group") for p in pts) else None
    dates = sorted({p["d"] for p in pts})
    groups: dict[str, list] = {}
    for p in pts:
        g = str(p.get(key) or "") if key else (p["d"] if len(dates) > 1 else "")
        groups.setdefault(g, []).append(p)
    out = []
    for g, ps in groups.items():
        ps = sorted(ps, key=lambda p: (p["v"] if lower else -p["v"], str(p.get("label") or "")))
        rows = [{"label": str(p.get("label") or ""), "org": str(p.get("org") or ""), "v": p["v"],
                 "value": pd.fmt_num(f, p["v"]), "w": round(max(0.0, min(100.0, 100 * p["v"] / top)), 2),
                 "hl": bool(hl.get("label")) and p.get("label") == hl.get("label") and (not hl.get("d") or str(hl["d"]) == p["d"]),
                 "date": pd.src_date(p["d"])} for p in ps]
        ds = sorted({p["d"] for p in ps})
        sub = ", ".join(pd.src_date(d) for d in ds)
        label = g if key else (f"Results published {sub}" if g else "")
        out.append({"label": label, "sub": sub if key else "", "rows": rows, "d0": ds[0]})
    out.sort(key=lambda x: x["d0"])   # groups in date order (stable for ties)
    refs = [{"label": str(x.get("label") or ""), "x": round(100 * float(x["v"]) / top, 2)}
            for x in (m.get("milestones") or []) if isinstance(x, dict) and x.get("v") is not None and 0 <= float(x["v"]) <= top]
    return {"groups": out, "lower": lower, "ticks": [{"x": round(100 * t / top, 2), "label": pd.fmt_num(f, t)} for t in ticks],
            "n": len(ticks) - 1, "refs": refs, "multi": len(out) > 1, "n_rows": len(pts),
            "hl": next((r["label"] for g in out for r in g["rows"] if r["hl"]), "")}


def enrich(ctx, m: dict) -> dict:
    """Adds the server-rendered pieces every metric section uses (growth wording, headline, sparkline, table, source)."""
    m["_g"] = growth(m)
    m["_h"] = _headline(m)
    sts, svs = _spark_points(m)
    m["_spark"] = pd.spark(svs, w=180, h=34, log=m.get("scale") == "log", ts=sts)
    m["_kind"] = chart_kind(m)
    m["_bars"] = bar_chart(m) if m["_kind"] == "bars" else None
    # milestones are "if the trend holds" dates only when there is a trend; otherwise they are reference levels
    m["_eta"] = _eta_cards(m) if m.get("trend") else []
    tl = (m.get("trend") or {}).get("line") or []
    ds = [p["d"] for p in m["points"]] + [p["d"] for s in m["series"] for p in s["points"]]
    m["_extrap"] = bool(tl and ds and str(tl[-1][0])[:10] > max(ds))
    m["_head"], m["_rows"], m["_table_note"] = _table(m)
    m["_src"] = m.get("source") if isinstance(m.get("source"), dict) else {}
    ds = [p["d"] for p in m["points"]] + [p["d"] for s in m["series"] for p in s["points"]]
    m["_n"] = len(ds)
    m["_label"] = (f"{m.get('title')}: {len(ds)} data points from {pd.src_date(min(ds))} to {pd.src_date(max(ds))}, "
                   f"{'logarithmic' if m.get('scale') == 'log' else 'linear'} scale. {m['_g']['sentence']}").strip()
    m["_url"] = ctx.u(f"/data/metrics/{m['_file']}")
    return m


def dataset_ld(ctx, m: dict, page_url: str) -> dict:
    """schema.org Dataset node for one metric file (CC BY source, citation and the JSON download)."""
    src = m.get("_src") or {}
    node = {"@type": "Dataset", "@id": f"{page_url}#m-{m['id']}", "name": str(m.get("title") or m["id"]),
            "description": str(m.get("answer") or m.get("question") or m.get("title") or m["id"])[:5000],
            "url": f"{page_url}#m-{m['id']}", "isAccessibleForFree": True,
            "distribution": [{"@type": "DataDownload", "encodingFormat": "application/json",
                              "contentUrl": ctx.abs_url(ctx.u(f"/data/metrics/{m['_file']}"))}],
            "publisher": {"@id": f"{ctx.site_url}/#org"}}
    if src.get("url"):
        node["isBasedOn"] = src["url"]
    if src.get("license_url") or src.get("license"):
        node["license"] = src.get("license_url") or src.get("license")
    if src.get("citation"):
        node["citation"] = src["citation"]
    if src.get("name"):
        node["creator"] = {"@type": "Organization", "name": src["name"]}
    if m.get("fetched"):
        node["dateModified"] = str(m["fetched"])
    return node


def _pdate(d: str) -> date:
    d = str(d)
    return pd.d_parse(d + ("-01-01" if len(d) == 4 else "-01" if len(d) == 7 else ""))


SATURATION = ((90, "Nearly solved"), (50, "Partly solved"), (0, "Mostly unsolved"))


def bench_rows(m: dict | None, today: date) -> list[dict]:
    """One row per benchmark series: best score to date, who set it and when, saturation and the 12-month change.
    Series points are best-to-date records, so the best is the highest value (pct, 0-100)."""
    if not m:
        return []
    cut = today - timedelta(days=365)
    out = []
    for i, s in enumerate(m["series"]):
        pts = sorted(s["points"], key=lambda p: str(p["d"]))
        try:
            dated = [(p, _pdate(p["d"])) for p in pts]
        except ValueError:
            continue
        best = max(pts, key=lambda p: (p["v"], str(p["d"])))   # a tie goes to the newest model, as in the file's records
        before = [p for p, d in dated if d <= cut]
        prev = max((p["v"] for p in before), default=None)
        recent = [p for p, d in dated if d > cut]
        v = best["v"]
        status = next(lbl for lim, lbl in SATURATION if v >= lim)
        if prev is None:
            change, change_t = None, f"First tracked {pd.src_date(pts[0]['d'])}"
        elif v > prev:
            change, change_t = round(v - prev, 1), f"{pd.signed(v - prev)} pts in 12 months"
        else:
            change, change_t = 0.0, "No new record in 12 months"
        name = str(s.get("name") or s.get("key") or f"Series {i + 1}")
        short, _, what = name.partition(" (")
        out.append({"i": i, "key": s.get("key") or f"s{i}", "name": name, "short": short, "what": what.rstrip(")"),
                    "v": v, "value": pd.fmt_num(m.get("format"), v), "label": best.get("label") or "",
                    "org": best.get("org") or "", "d": best["d"], "date": pd.src_date(best["d"]), "status": status,
                    "solved": v >= 90, "change": change, "change_t": change_t, "records": len(pts),
                    "records_12m": len(recent), "first": pd.src_date(pts[0]["d"]), "d0": str(pts[0]["d"]),
                    "spark": pd.spark([p["v"] for p in pts], w=160, h=30, lo=0, hi=100,
                                      ts=[d.toordinal() for _, d in dated])})
    return out


def bench_summary(rows: list[dict]) -> dict | None:
    """Headline for the glance card and /data/: newest record and how many benchmarks are above 90%."""
    if not rows:
        return None
    newest = max(rows, key=lambda r: str(r["d"]))
    return {"n": len(rows), "solved": sum(r["solved"] for r in rows), "newest": newest,
            "lowest": min(rows, key=lambda r: r["v"])}


def _find(metrics: list[dict], *keys: str) -> dict | None:
    for k in keys:
        for m in metrics:
            if k in str(m.get("id", "")).lower():
                return m
    return None


# --------------------------------------------------------------------------- build

def build(ctx) -> None:
    metrics, milestones, publish = load_metrics(metrics_dir(ctx))
    for f in publish:   # every file, legal-*.json included (those are charted on /benchmarks/)
        ctx.write(f"/data/metrics/{f.name}", f.read_bytes())
    metrics = [enrich(ctx, m) for m in metrics if not is_legal(m)]

    horizon = _find(metrics, "horizon", "metr")
    compute = _find(metrics, "training-compute", "compute")
    eta_metric = horizon if horizon and horizon["_eta"] else next((m for m in metrics if m["_eta"]), None)

    # ---- superintelligence in our own news data
    stories = ctx.stories
    si = [s for s in stories if si_match(s)]
    latest_day = pd.d_parse(stories[0]["day"]) if stories else ctx.build_time.date()
    first_m = date(latest_day.year, latest_day.month, 1)
    for _ in range(23):
        first_m = (first_m - timedelta(days=1)).replace(day=1)
    months: dict[str, list[int]] = {}
    m_ = first_m
    while m_ <= latest_day:
        months[m_.strftime("%Y-%m")] = [0, 0, 0]
        m_ = (m_.replace(day=28) + timedelta(days=4)).replace(day=1)
    for s in stories:
        k = s["day"][:7]
        if k in months:
            months[k][2] += 1
    for s in si:
        k = s["day"][:7]
        if k in months:
            months[k][0 if s["side"] == "good" else 1] += 1
    while len(months) > 6 and months[next(iter(months))][2] == 0:
        months.pop(next(iter(months)))
    news_rows = [{"m": k, "label": pd.d_fmt(date(int(k[:4]), int(k[5:]), 1), "month"), "good": v[0], "bad": v[1],
                  "total": v[0] + v[1], "all": v[2], "share": pd.pct(v[0] + v[1], v[2]), "good_pct": pd.pct(v[0], v[0] + v[1])}
                 for k, v in months.items()]
    y_cut = (latest_day - timedelta(days=364)).isoformat()
    si_year = [s for s in si if s["day"] >= y_cut]
    all_year = sum(1 for s in stories if s["day"] >= y_cut)
    news = {
        "total": len(si), "year": len(si_year), "year_share": pd.pct(len(si_year), all_year),
        "good_pct": pd.pct(sum(1 for s in si if s["side"] == "good"), len(si)),
        "year_good_pct": pd.pct(sum(1 for s in si_year if s["side"] == "good"), len(si_year)),
        "rows": news_rows, "recent": sorted(si[:40], key=lambda s: (-s["importance"], s["day"]))[:8],
        "first_label": news_rows[0]["label"] if news_rows else "",
    }
    news["recent"].sort(key=lambda s: s["dt"], reverse=True)

    # ---- FAQ (every number is read from a file or counted from the stories)
    faq: list[tuple[str, str]] = [(
        "What is superintelligence?",
        "Superintelligence usually means an AI system that is far better than the best humans at nearly every intellectual task: "
        "science, engineering, strategy and persuasion among them. Artificial general intelligence (AGI) usually names the step "
        "before it: systems that match people across most tasks. Neither has an agreed test, so this page tracks the things that "
        "can be measured on the way there.")]
    for m, q in ((horizon, "How long a task can AI agents do on their own?"),
                 (compute, "How fast is the computing power used to train AI growing?"),
                 (_find(metrics, "inference-price"), "How fast is AI getting cheaper to use?")):
        if not m or not (m.get("answer") or m["_g"]["sentence"]):
            continue
        a = str(m.get("answer") or m["_g"]["sentence"])
        future = [x for x in m["_eta"] if "already" not in x["note"].lower() and "passed" not in x["note"].lower()]
        if m is horizon and future:
            a += " If that trend held, it would reach " + "; ".join(f"{x['label']} around {x['when']}" for x in future[:3]) + \
                 ". These dates extend the trend line; they are not predictions."
        if m["_src"].get("name"):
            a += f" Source: {m['_src']['name']}."
        faq.append((q, a))
    faq.append((
        "When will AI become superintelligent?",
        "Nobody knows, and this page does not predict a date. The charts show measured trends and, as dashed lines, what those "
        "trends would reach if they continued. Trends like these can slow down: computing power, money, data and energy all have "
        "limits, and a benchmark score is not the same as general ability."))
    if metrics:
        names = sorted({m["_src"].get("name") for m in metrics if m["_src"].get("name")})
        faq.append(("Where does this data come from?",
                    "From public research datasets, cited with their license under each chart: " + ", ".join(names) + ". "
                    "We copy each dataset's numbers as published and re-fit nothing by hand; the raw files are linked at the bottom of the page."
                    if names else "From public research datasets, cited under each chart."))
    faq.append((
        "How do you count superintelligence stories in the news?",
        f"We count stories whose title, tags or summary mention AGI, artificial general intelligence, superintelligence, ASI, "
        f"recursive self-improvement, an intelligence explosion or AI alignment. {len(si):,} of our {len(stories):,} stories match"
        + (f"; in the last 12 months it is {len(si_year):,} stories, {news['year_share']}% of all coverage, and "
           f"{news['year_good_pct']}% of them are Good AI." if si_year and news["year_good_pct"] is not None else ".")))

    page_url = ctx.abs_url(ctx.u(PATH))
    datasets = [dataset_ld(ctx, m, page_url) for m in metrics]
    description = ("How fast is AI growing? Charts of training compute, data, model size, cost, hardware, benchmarks and the "
                   "length of tasks AI can do, from public datasets, with trends and clearly labeled extrapolations.")
    if horizon and horizon["_g"]["double"]:
        description = (f"How fast is AI growing toward superintelligence? Data-backed charts: AI task length {horizon['_g']['double']}"
                       + (f", training compute {compute['_g']['rate']}" if compute and compute["_g"]["rate"] else "") + ". Sources cited.")
    webpage = {"@type": "WebPage", "@id": page_url, "url": page_url, "name": TITLE, "description": description,
               "isPartOf": {"@id": f"{ctx.site_url}/#website"}, "dateModified": ctx.iso(ctx.build_time),
               "about": [{"@type": "Thing", "name": "Superintelligence"}, {"@type": "Thing", "name": "Artificial general intelligence"}]}
    faq_ld = {"@type": "FAQPage", "@id": page_url + "#faq",
              "mainEntity": [{"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": a}} for q, a in faq]}
    jsonld = ctx.ld(ctx.org_ld(), webpage, *datasets, faq_ld,
                    ctx.breadcrumbs_ld([("Home", "/"), ("Data", "/data/"), ("Superintelligence watch", PATH)]))

    payload = {"today": latest_day.isoformat(), "news": [[r["m"], r["good"], r["bad"], r["all"]] for r in news_rows]}
    ctx.render(
        "superintelligence.html", PATH, title=TITLE, description=description,
        og_image=ctx.abs_url(ctx.u("/static/img/og-default.png")), jsonld=jsonld,
        metrics=metrics, milestones=milestones, eta_metric=eta_metric, news=news, faq=faq, payload=payload,
        src_date=pd.src_date, signed=pd.signed, d_fmt=pd.d_fmt,
        charts_css_v=ctx.asset_hash(ctx.web / "static/css/charts.css"),
        charts_js_v=ctx.asset_hash(ctx.web / "static/js/charts.js"),
    )
    ctx.sitemap.append((PATH, ctx.build_time, "weekly"))
    bits = [f"{m.get('title')}: {m['_g']['primary']}" for m in metrics if m["_g"]["primary"]][:5]
    ctx.llms.append(f"- [Superintelligence watch]({page_url}): data-backed charts of how fast AI is growing (compute, data, "
                    f"cost, hardware, benchmarks, task length) with sources and labeled extrapolations"
                    + (". " + "; ".join(bits) if bits else "") + ".")

    # ---- home "AI at a glance" strip (rendered by _glance.html; works with JS off)
    o = ctx.outlook
    rows = pd.daily_rows(o) if o else []
    home: dict = {"css": ctx.u("/static/css/charts.css") + "?v=" + ctx.asset_hash(ctx.web / "static/css/charts.css"),
                  "data_url": ctx.u("/data/"), "si_url": ctx.u(PATH)}
    if rows:
        w30 = next((w for w in o["windows"] if w["key"] == "30d"), None)
        wk12 = pd.rolling_weeks(rows, 12)
        home["split"] = {**(w30 or {}), "spark": pd.spark([pd.pct(g, g + b) for g, b, _ in wk12], w=180, h=30)}
        wk26 = pd.rolling_weeks(rows, 26)
        tot = [g + b for g, b, _ in wk26]
        home["volume"] = {"week": tot[-1], "prev": tot[-2] if len(tot) > 1 else None,
                          "delta": pd.pct(tot[-1] - tot[-2], tot[-2], 0) if len(tot) > 1 and tot[-2] else None,
                          "avg": round(sum(tot) / len(tot)) if tot else 0, "spark": pd.spark(tot, w=180, h=30)}
    for key, m in (("compute", compute), ("horizon", horizon)):
        if m:
            home[key] = {"title": m.get("title"), "value": m["_h"]["value"], "chip": m["_g"]["chip"], "latest": m["_h"]["latest"],
                         "text": m["_h"]["text"] or m["_h"]["latest"], "spark": m["_spark"], "anchor": f"{ctx.u(PATH)}#m-{m['id']}"}
    ctx.home.update(home)
