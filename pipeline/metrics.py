"""Superintelligence / AI-growth metrics: fetch open datasets, normalize, fit trends.

Usage:
    python -m pipeline.metrics                 # download sources, rebuild every metric
    python -m pipeline.metrics --only training-compute,metr-time-horizon
    python -m pipeline.metrics --offline       # re-normalize from data/cache/metrics_raw/
    python -m pipeline.metrics --strict        # exit 1 if any metric failed (default: warn only)

Raw downloads go to data/cache/metrics_raw/ (gitignored). One normalized JSON per metric is
written to data/metrics/<id>.json (committed), plus data/metrics/index.json (display order).
data/metrics/milestones.json is a hand-curated timeline; this script never writes it.

Two groups of files ("group" key): "general" (AI growth: Epoch AI, METR) and "legal" (legal AI,
ids legal-*, charted on /benchmarks/). Every downloaded source is openly licensed for republishing
with attribution (CC BY 4.0). Three legal files are small curated tables of figures quoted from
CC BY papers (plus, for the bar exam, figures from a model announcement), each with its citation;
they need no download and are dated by LEGAL_VERIFIED, the day the figures were checked. The
license and the citation are recorded in each file. Rules:
  * stdlib + pyyaml only; the log-linear OLS trend fit is written out by hand below.
  * If a source fails to download or parse, the last committed JSON is kept and a warning is
    printed. A metric with no points is never written.
  * Deterministic: the same raw files give byte-identical output. A file is only rewritten when
    something other than its "fetched" date changed, so weekly runs don't create noise commits.

File contract (the site's chart front end reads these keys):
  id, group ("general"|"legal"), title, question, answer, unit, axis_label, scale ("log"|"linear"),
  format ("sci"|"pct"|"usd"|"hours"|"int"|"float"), source{name, dataset, url, license,
  license_url, citation}, fetched (YYYY-MM-DD), points[{d, v, label, org, frontier, study?}] (d is YYYY-MM-DD,
  or YYYY-MM for monthly counts),
  series[{key, name, points}], trend{method, from, to, per_year, doubling_months, r2, line} | null,
  milestones[{label, v, eta, note}], headline{value, text, latest{label, v, d}}, notes.
  Trend conventions: per_year is the multiplicative change per year on log-scale metrics
  (4.2 = 4.2x more each year; 0.025 = 40x cheaper each year). doubling_months is the doubling
  time in months; it is negative when the quantity falls (then it is minus the halving time).
  On linear-scale metrics (the capabilities index) per_year is units gained per year and
  doubling_months is null.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import re
import sys
import time
import urllib.error
import urllib.request
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import yaml

from pipeline.common import DATA, now_utc

RAW_DIR = DATA / "cache" / "metrics_raw"
OUT_DIR = DATA / "metrics"
USER_AGENT = "AIForcastsBot/1.0 (+https://aiforcasts.com/about/)"
TIMEOUT = 60
CC_BY = ("CC BY 4.0", "https://creativecommons.org/licenses/by/4.0/")

# --------------------------------------------------------------------------- sources

SOURCES: dict[str, dict] = {
    "epoch_notable": {"url": "https://epoch.ai/data/notable_ai_models.csv", "file": "notable_ai_models.csv"},
    "epoch_frontier": {"url": "https://epoch.ai/data/frontier_ai_models.csv", "file": "frontier_ai_models.csv"},
    "epoch_hardware": {"url": "https://epoch.ai/data/ml_hardware.csv", "file": "ml_hardware.csv"},
    "epoch_benchmarks": {"url": "https://epoch.ai/data/benchmark_data.zip", "file": "benchmark_data.zip"},
    "epoch_clusters": {"url": "https://epoch.ai/data/gpu_clusters.csv", "file": "gpu_clusters.csv"},
    "epoch_dc_timelines": {"url": "https://epoch.ai/data/data_centers/data_center_timelines.csv",
                           "file": "data_center_timelines.csv"},
    "epoch_dc": {"url": "https://epoch.ai/data/data_centers/data_centers.csv", "file": "data_centers.csv"},
    "epoch_prices": {"url": "https://epoch.ai/data/charts/llm-inference-price-trends/lowest_price_models_data.csv",
                     "file": "lowest_price_models_data.csv"},
    "metr": {"url": "https://metr.org/assets/benchmark_results_1_1.yaml", "file": "metr_benchmark_results_1_1.yaml"},
    "charlotin_cases": {"url": "https://www.damiencharlotin.com/hallucinations/hallucinations/download.csv",
                        "file": "charlotin_ai_hallucination_cases.csv"},
}


def _source(name: str, dataset: str, url: str, citation: str, license: tuple[str, str] = CC_BY) -> dict:
    return {"name": name, "dataset": dataset, "url": url, "license": license[0],
            "license_url": license[1], "citation": citation}


def src_epoch_models(fetched: str) -> dict:
    return _source("Epoch AI", "Data on AI models (Notable and Frontier AI models)", "https://epoch.ai/data/ai-models",
                   "Epoch AI, 'Data on AI models'. Published online at epoch.ai. Retrieved from "
                   f"'https://epoch.ai/data/ai-models' [online resource]. Accessed {fetched}.")


def src_epoch_hardware(fetched: str) -> dict:
    return _source("Epoch AI", "Data on machine learning hardware", "https://epoch.ai/data/machine-learning-hardware",
                   "Epoch AI, 'Data on machine learning hardware'. Published online at epoch.ai. Retrieved from "
                   f"'https://epoch.ai/data/machine-learning-hardware' [online resource]. Accessed {fetched}.")


def src_epoch_benchmarks(fetched: str) -> dict:
    return _source("Epoch AI", "Capabilities & benchmarking (Benchmarking Hub)", "https://epoch.ai/benchmarks",
                   "Epoch AI, 'Capabilities & benchmarking'. Published online at epoch.ai. Retrieved from "
                   f"'https://epoch.ai/benchmarks' [online resource]. Accessed {fetched}.")


def src_epoch_eci(fetched: str) -> dict:
    return _source("Epoch AI", "Epoch Capabilities Index (ECI)", "https://epoch.ai/eci",
                   "Epoch AI, 'Epoch Capabilities Index'. Published online at epoch.ai. Retrieved from "
                   f"'https://epoch.ai/eci' [online resource]. Accessed {fetched}.")


def src_epoch_clusters(fetched: str) -> dict:
    return _source("Epoch AI", "Data on GPU clusters; AI data centers", "https://epoch.ai/data/ai-data-centers",
                   "Epoch AI, 'Data on GPU clusters'. Published online at epoch.ai. Retrieved from "
                   "'https://epoch.ai/data/gpu-clusters' [online resource]; Epoch AI, 'AI data centers'. Published "
                   f"online at epoch.ai. Retrieved from 'https://epoch.ai/data/ai-data-centers'. Accessed {fetched}.")


def src_epoch_prices(fetched: str) -> dict:
    return _source("Epoch AI", "LLM inference prices have fallen rapidly but unequally across tasks (data insight)",
                   "https://epoch.ai/data-insights/llm-inference-price-trends",
                   "Ben Cottier, Ben Snodin, David Owen and Tom Adamczewski (2025), 'LLM inference prices have "
                   "fallen rapidly but unequally across tasks'. Published online at epoch.ai. Retrieved from "
                   f"'https://epoch.ai/data-insights/llm-inference-price-trends' [online resource]. Accessed {fetched}.")


def src_metr(fetched: str) -> dict:
    return _source("METR", "Task-Completion Time Horizons of Frontier AI Models (Time Horizon 1.1)",
                   "https://metr.org/time-horizons/",
                   "METR, 'Task-Completion Time Horizons of Frontier AI Models' (2026). "
                   f"https://metr.org/time-horizons/. Data: metr.org/assets/benchmark_results_1_1.yaml. Accessed {fetched}.")


# --------------------------------------------------------------------------- download / cache

class SourceError(Exception):
    pass


def _meta_path() -> Path:
    return RAW_DIR / "_meta.json"


def _load_meta() -> dict:
    try:
        return json.loads(_meta_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _save_meta(meta: dict) -> None:
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    _meta_path().write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def download(key: str, retries: int = 2) -> bytes:
    """GET a source URL with the bot user agent; retries with backoff on network errors / 5xx."""
    url = SOURCES[key]["url"]
    last: Exception | None = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                body = r.read()
                ctype = r.headers.get("Content-Type", "")
            if not body:
                raise SourceError(f"{url}: empty body")
            # Epoch serves its 404 page as HTML with status 200 in some setups; refuse HTML for data files.
            if "text/html" in ctype.lower() or body[:15].lower().startswith((b"<!doctype html", b"<html")):
                raise SourceError(f"{url}: got HTML instead of data")
            return body
        except urllib.error.HTTPError as e:
            last = e
            if e.code < 500 and e.code != 429:
                break
        except (urllib.error.URLError, TimeoutError, OSError, SourceError) as e:
            last = e
        if attempt < retries:
            time.sleep(2 * (attempt + 1))
    raise SourceError(f"{key}: {last}")


def get_sources(keys: list[str], offline: bool) -> tuple[dict[str, Path], dict[str, str], dict[str, str]]:
    """Return ({key: raw path}, {key: fetched YYYY-MM-DD}, {key: error}) for the requested sources."""
    meta = _load_meta()
    paths: dict[str, Path] = {}
    fetched: dict[str, str] = {}
    errors: dict[str, str] = {}
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    for key in keys:
        path = RAW_DIR / SOURCES[key]["file"]
        if offline:
            if not path.exists():
                errors[key] = f"no cached raw file {path} (run once without --offline)"
                continue
            paths[key] = path
            fetched[key] = meta.get(key, {}).get("fetched") or datetime.fromtimestamp(
                path.stat().st_mtime, timezone.utc).strftime("%Y-%m-%d")
            continue
        try:
            body = download(key)
        except SourceError as e:
            errors[key] = str(e)
            continue
        tmp = path.with_suffix(path.suffix + ".part")
        tmp.write_bytes(body)
        tmp.replace(path)
        today = now_utc().strftime("%Y-%m-%d")
        meta[key] = {"url": SOURCES[key]["url"], "fetched": today, "bytes": len(body),
                     "sha256": hashlib.sha256(body).hexdigest()}
        paths[key] = path
        fetched[key] = today
    if not offline:
        _save_meta(meta)
    return paths, fetched, errors


# --------------------------------------------------------------------------- parsing helpers

DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})")


def parse_day(s) -> str | None:
    """'2023-03-14', '2023-03-14T00:00:00Z' or a date object -> '2023-03-14'; else None."""
    if isinstance(s, (date, datetime)):
        return s.strftime("%Y-%m-%d")
    m = DATE_RE.match(str(s or "").strip())
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
    except ValueError:
        return None


MONTH_RE = re.compile(r"^(\d{4})-(\d{2})$")


def point_day(d) -> str | None:
    """A point date: a full day (YYYY-MM-DD) or, for monthly counts, a month (YYYY-MM). None if invalid."""
    s = str(d or "")
    m = MONTH_RE.match(s)
    if m:
        return s if 1 <= int(m.group(2)) <= 12 else None
    return s if parse_day(s) == s else None


def num(s) -> float | None:
    """Parse a positive finite number from a CSV cell; None for blanks, zero, junk.

    Cells holding several values ("2167000000000,36000000000000") are ambiguous and give None.
    """
    t = str(s if s is not None else "").strip()
    if "," in t:
        return None
    try:
        v = float(t)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(v) or v <= 0:
        return None
    return v


def sig(v: float, n: int = 4) -> float:
    """Round to n significant figures (keeps files small and diffs stable)."""
    if v == 0 or not math.isfinite(v):
        return v
    return float(f"{v:.{n}g}")


def read_csv(path_or_text) -> list[dict]:
    if isinstance(path_or_text, Path):
        text = path_or_text.read_text(encoding="utf-8-sig")
    else:
        text = path_or_text
    return list(csv.DictReader(io.StringIO(text)))


def clean_org(s: str) -> str:
    """'Microsoft #confident,Microsoft' -> 'Microsoft' (drops Epoch's #confidence tags and duplicates)."""
    s = re.sub(r"\s*#\w+", "", s or "")
    parts = [p.strip() for p in s.split(",") if p.strip()]
    out: list[str] = []
    for p in parts:
        if p not in out:
            out.append(p)
    return ", ".join(out)


# --------------------------------------------------------------------------- trend fitting

def decimal_year(d: str) -> float:
    dt = date.fromisoformat(d)
    start = date(dt.year, 1, 1)
    days = (date(dt.year + 1, 1, 1) - start).days
    return dt.year + (dt - start).days / days


def from_decimal_year(y: float) -> str:
    year = int(math.floor(y))
    start = date(year, 1, 1)
    days = (date(year + 1, 1, 1) - start).days
    return (start + timedelta(days=round((y - year) * days))).isoformat()


def ols(xs: list[float], ys: list[float]) -> tuple[float, float, float]:
    """Ordinary least squares y = a + b*x. Returns (a, b, r2)."""
    n = len(xs)
    if n < 3:
        raise ValueError("need at least 3 points for a trend fit")
    mx = sum(xs) / n
    my = sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx == 0:
        raise ValueError("all x values identical")
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    b = sxy / sxx
    a = my - b * mx
    ss_tot = sum((y - my) ** 2 for y in ys)
    ss_res = sum((y - (a + b * x)) ** 2 for x, y in zip(xs, ys))
    r2 = 1.0 - ss_res / ss_tot if ss_tot > 0 else 1.0
    return a, b, r2


def fit_loglinear(points: list[dict], start: str, extend_years: float = 2.0, method: str | None = None,
                  end: str | None = None, extend_from: str | None = None) -> dict:
    """Fit log10(v) = a + b*year over points dated >= start (and <= end). Returns a contract trend dict.

    The drawn line runs from `start` to `extend_years` past `extend_from` (default: the last fitted point;
    builders pass the chart's last data point).
    """
    pts = [p for p in points if p["d"] >= start and (end is None or p["d"] <= end) and p["v"] > 0]
    xs = [decimal_year(p["d"]) for p in pts]
    ys = [math.log10(p["v"]) for p in pts]
    a, b, r2 = ols(xs, ys)
    per_year = 10 ** b
    doubling_months = 12 * math.log10(2) / b if b != 0 else None
    last = max(p["d"] for p in pts)
    x0 = decimal_year(start)
    x1 = decimal_year(max(last, extend_from or last)) + extend_years
    return {
        "method": method or f"log-linear OLS over {len(pts)} points since {start[:4]}",
        "from": start,
        "to": last,
        "per_year": sig(per_year, 3),
        "doubling_months": round(doubling_months, 1) if doubling_months is not None else None,
        "r2": round(r2, 2),
        "n": len(pts),
        "line": [[from_decimal_year(x0), sig(10 ** (a + b * x0))], [from_decimal_year(x1), sig(10 ** (a + b * x1))]],
        "_a": a, "_b": b,
    }


def fit_linear(points: list[dict], start: str, extend_years: float = 2.0, method: str | None = None,
               extend_from: str | None = None) -> dict:
    pts = [p for p in points if p["d"] >= start]
    xs = [decimal_year(p["d"]) for p in pts]
    ys = [p["v"] for p in pts]
    a, b, r2 = ols(xs, ys)
    last = max(p["d"] for p in pts)
    x0 = decimal_year(start)
    x1 = decimal_year(max(last, extend_from or last)) + extend_years
    return {
        "method": method or f"linear OLS over {len(pts)} points since {start[:4]}",
        "from": start,
        "to": last,
        "per_year": round(b, 2),
        "doubling_months": None,
        "r2": round(r2, 2),
        "n": len(pts),
        "line": [[from_decimal_year(x0), round(a + b * x0, 2)], [from_decimal_year(x1), round(a + b * x1, 2)]],
        "_a": a, "_b": b,
    }


def eta_for(trend: dict, target: float) -> str | None:
    """Month (YYYY-MM) when a log-linear trend reaches target; None if the trend is flat or falling."""
    a, b = trend["_a"], trend["_b"]
    if b <= 0:
        return None
    return from_decimal_year((math.log10(target) - a) / b)[:7]


def public_trend(trend: dict | None) -> dict | None:
    if trend is None:
        return None
    return {k: v for k, v in trend.items() if not k.startswith("_") and k != "n"}


# --------------------------------------------------------------------------- formatting helpers

SUPERSCRIPT = str.maketrans("-0123456789", "⁻⁰¹²³⁴⁵⁶⁷⁸⁹")
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def fmt_sci(v: float, digits: int = 2) -> str:
    """5.0e26 -> '5×10²⁶'; 3.8e25 -> '3.8×10²⁵'."""
    if v <= 0:
        return str(v)
    exp = int(math.floor(math.log10(v)))
    mant = v / 10 ** exp
    m = f"{mant:.{digits - 1}f}".rstrip("0").rstrip(".")
    if m == "10":
        m, exp = "1", exp + 1
    return f"{m}×10{str(exp).translate(SUPERSCRIPT)}"


def fmt_big(v: float) -> str:
    """Human-scale numbers: 1.5 million, 405 billion, 15.6 trillion; sci beyond quadrillions."""
    for div, word in ((1e15, "quadrillion"), (1e12, "trillion"), (1e9, "billion"), (1e6, "million")):
        if v >= div:
            if v >= div * 1000:
                return fmt_sci(v)
            x = v / div
            s = f"{x:.1f}".rstrip("0").rstrip(".") if x < 100 else f"{x:.0f}"
            return f"{s} {word}"
    return f"{v:,.0f}"


def fmt_usd(v: float) -> str:
    if v >= 1e9:
        return f"${v / 1e9:.1f} billion".replace(".0 ", " ")
    if v >= 1e6:
        return f"${v / 1e6:.0f} million"
    if v >= 1:
        return f"${v:,.2f}" if v < 100 else f"${v:,.0f}"
    return f"${sig(v, 2):g}"


def fmt_month(d: str) -> str:
    return f"{MONTHS[int(d[5:7]) - 1]} {d[:4]}"


def fmt_factor(x: float) -> str:
    return f"{x:.1f}×" if x < 10 else f"{x:.0f}×"


def fmt_hours(h: float) -> str:
    if h < 1:
        return f"{h * 60:.0f} minutes"
    return f"{h:.1f} hours".replace(".0 hours", " hours")


# --------------------------------------------------------------------------- Epoch AI models

MODEL_START = "2010-01-01"


def load_models(paths: dict[str, Path]) -> list[dict]:
    """Notable models plus frontier models that aren't in the notable set (same columns)."""
    notable = read_csv(paths["epoch_notable"])
    frontier = read_csv(paths["epoch_frontier"]) if "epoch_frontier" in paths else []
    if not notable or "Training compute (FLOP)" not in notable[0]:
        raise SourceError("notable_ai_models.csv: unexpected columns")
    seen = {r.get("Model") for r in notable}
    rows = notable + [r for r in frontier if r.get("Model") not in seen]
    frontier_names = {r.get("Model") for r in frontier}
    out = []
    for r in rows:
        d = parse_day(r.get("Publication date"))
        name = (r.get("Model") or "").strip()
        if not d or not name:
            continue
        out.append({
            "d": d, "label": name, "org": clean_org(r.get("Organization", "")),
            "frontier": str(r.get("Frontier model", "")).strip().lower() == "true" or name in frontier_names,
            "compute": num(r.get("Training compute (FLOP)")),
            "params": num(r.get("Parameters")),
            "data": num(r.get("Training dataset size (total)")),
            "cost": num(r.get("Training compute cost (2023 USD)")),
            "domain": r.get("Domain", "") or "",
            "confidence": (r.get("Confidence") or "").strip(),
            "base": (r.get("Base model") or "").strip(),
        })
    return out


def last_day(points: list[dict]) -> str:
    return max(p["d"] for p in points)


def model_points(models: list[dict], field: str, keep=lambda m: True) -> list[dict]:
    pts = [{"d": m["d"], "v": sig(m[field]), "label": m["label"], "org": m["org"], "frontier": m["frontier"]}
           for m in models if m[field] and m["d"] >= MODEL_START and keep(m)]
    pts.sort(key=lambda p: (p["d"], p["label"]))
    return pts


def record(points: list[dict], lowest: bool = False) -> dict:
    """The record holder (highest, or lowest) value; ties go to the earliest point."""
    target = min(p["v"] for p in points) if lowest else max(p["v"] for p in points)
    p = min((p for p in points if p["v"] == target), key=lambda p: (p["d"], p["label"]))
    return {"label": p["label"], "v": p["v"], "d": p["d"]}


def build_training_compute(ctx: dict) -> dict:
    models = load_models(ctx["paths"])
    pts = model_points(models, "compute")
    frontier = [p for p in pts if p["frontier"]]
    trend = fit_loglinear(frontier, "2018-01-01", extend_from=last_day(pts),
                          method="log-linear OLS over Epoch AI frontier models (top 5 by training compute at release) since 2018")
    top = record(pts)
    top_m = next(m for m in models if m["label"] == top["label"])
    missing = sum(1 for m in models if m["frontier"] and not m["compute"] and m["d"] >= "2023-01-01")
    milestones = []
    for target, lab in ((1e27, "10²⁷ FLOP"), (1e28, "10²⁸ FLOP"), (1e29, "10²⁹ FLOP")):
        if target > top["v"]:
            eta = eta_for(trend, target)
            if eta:
                note = ("The trend line passed this level, but no model in Epoch's data has reached it yet"
                        if eta < ctx["fetched"][:7] else "When the frontier trend line reaches this level, if the trend holds")
                milestones.append({"label": lab, "v": target, "eta": eta, "note": note})
    return {
        "id": "training-compute",
        "title": "Training compute of notable AI models",
        "question": "How much computing power goes into training the largest AI models?",
        "answer": (f"The computing power used to train frontier AI models has grown about {fmt_factor(trend['per_year'])} "
                   f"per year since 2018, doubling roughly every {trend['doubling_months']:.0f} months. The largest "
                   f"training run in Epoch AI's database is {top['label']} ({top_m['org']}, {fmt_month(top['d'])}), "
                   f"estimated at {fmt_sci(top['v'])} FLOP."),
        "unit": "FLOP", "axis_label": "Training compute (FLOP)", "scale": "log", "format": "sci",
        "source": src_epoch_models(ctx["fetched"]),
        "points": pts, "series": [], "trend": trend, "milestones": milestones,
        "headline": {"value": fmt_factor(trend["per_year"]), "text": "more training compute for frontier AI models every year",
                     "latest": top},
        "notes": (f"Values are Epoch AI estimates (the top one is rated '{top_m['confidence'] or 'unrated'}'; Epoch's "
                  "'Likely' means within ~10×, 'Speculative' within ~30×), and "
                  f"{missing} frontier models released since 2023 have no public estimate. 'Frontier' follows Epoch's "
                  "definition: top 5 by training compute at release. Epoch's own trend estimate is 5× per year since "
                  "2020 for frontier language models."),
    }


def build_training_data(ctx: dict) -> dict:
    models = load_models(ctx["paths"])
    # Fine-tunes (rows with a base model) record only their fine-tuning data, so they are left out.
    pts = model_points(models, "data", keep=lambda m: "Language" in m["domain"] and not m["base"])
    frontier = [p for p in pts if p["frontier"]]
    trend = fit_loglinear(frontier, "2018-01-01", extend_from=last_day(pts),
                          method="log-linear OLS over Epoch AI frontier language models with a known dataset size "
                                 "since 2018 (fine-tunes excluded)")
    top = record(pts)
    return {
        "id": "training-data",
        "title": "Training data used by language models",
        "question": "How fast is the amount of data used to train AI language models growing?",
        "answer": (f"Frontier language models have been trained on about {fmt_factor(trend['per_year'])} more data each "
                   f"year since 2018, doubling roughly every {trend['doubling_months']:.0f} months. The largest "
                   f"dataset in Epoch AI's records is {fmt_big(top['v'])} data points (mostly tokens) for "
                   f"{top['label']} ({fmt_month(top['d'])})."),
        "unit": "tokens", "axis_label": "Training dataset size (tokens; some older entries in words)",
        "scale": "log", "format": "sci",
        "source": src_epoch_models(ctx["fetched"]),
        "points": pts, "series": [], "trend": trend, "milestones": [],
        "headline": {"value": fmt_factor(trend["per_year"]), "text": "more training data for frontier language models every year",
                     "latest": top},
        "notes": ("Pre-trained language and multimodal-language models only; fine-tunes are left out because Epoch "
                  "records only their fine-tuning data. Epoch records recent models in tokens and some older ones in "
                  "words (about 0.75 words per token), which is small next to the orders-of-magnitude growth. Many "
                  "recent frontier labs no longer disclose dataset size."),
    }


def build_parameters(ctx: dict) -> dict:
    models = load_models(ctx["paths"])
    pts = model_points(models, "params")
    frontier = [p for p in pts if p["frontier"]]
    trend = fit_loglinear(frontier, "2018-01-01", extend_from=last_day(pts),
                          method="log-linear OLS over Epoch AI frontier models with a known parameter count since 2018")
    top = record(pts)
    recent = [m for m in models if m["frontier"] and m["d"] >= "2024-01-01"]
    disclosed = sum(1 for m in recent if m["params"])
    return {
        "id": "parameters",
        "title": "Parameter count of notable AI models",
        "question": "How large (in parameters) are the biggest AI models?",
        "answer": (f"The parameter count of frontier AI models with published sizes has grown about "
                   f"{fmt_factor(trend['per_year'])} per year since 2018. The largest disclosed or estimated model in "
                   f"Epoch AI's database has {fmt_big(top['v'])} parameters ({top['label']}, {fmt_month(top['d'])})."),
        "unit": "parameters", "axis_label": "Parameters", "scale": "log", "format": "sci",
        "source": src_epoch_models(ctx["fetched"]),
        "points": pts, "series": [], "trend": trend, "milestones": [],
        "headline": {"value": fmt_factor(trend["per_year"]), "text": "more parameters in frontier AI models every year",
                     "latest": top},
        "notes": (f"Only {disclosed} of {len(recent)} frontier models released since 2024 have a public parameter "
                  "count, so the recent trend is uncertain. Mixture-of-experts models are counted by total, not "
                  "active, parameters."),
    }


def build_training_cost(ctx: dict) -> dict:
    models = load_models(ctx["paths"])
    pts = model_points(models, "cost")
    frontier = [p for p in pts if p["frontier"]]
    trend = fit_loglinear(frontier, "2020-01-01", extend_from=last_day(pts),
                          method="log-linear OLS over Epoch AI frontier models with a cost estimate since 2020")
    top = record(pts)
    return {
        "id": "training-cost",
        "title": "Cost of training frontier AI models",
        "question": "How much does it cost to train a frontier AI model?",
        "answer": (f"The compute cost of training frontier AI models has grown about {fmt_factor(trend['per_year'])} per "
                   f"year since 2020, doubling roughly every {trend['doubling_months']:.0f} months. The most expensive "
                   f"training run in Epoch AI's estimates is {top['label']} "
                   f"({fmt_month(top['d'])}) at about {fmt_usd(top['v'])} in 2023 dollars."),
        "unit": "USD (2023)", "axis_label": "Training compute cost (2023 US dollars)", "scale": "log", "format": "usd",
        "source": src_epoch_models(ctx["fetched"]),
        "points": pts, "series": [], "trend": trend, "milestones": [],
        "headline": {"value": fmt_factor(trend["per_year"]), "text": "higher cost to train frontier AI models every year",
                     "latest": top},
        "notes": ("Epoch's amortized hardware plus energy cost of the final training run, in 2023 US dollars. It "
                  "excludes research staff, experiments and failed runs, so total development cost is higher. "
                  "Only some models have a cost estimate. Epoch's own trend estimate is 3.5× per year since 2020."),
    }


# --------------------------------------------------------------------------- Epoch AI hardware

def _hw_rows(paths: dict[str, Path]) -> list[dict]:
    rows = read_csv(paths["epoch_hardware"])
    if not rows or "Tensor-FP16/BF16 performance (FLOP/s)" not in rows[0]:
        raise SourceError("ml_hardware.csv: unexpected columns")
    out = []
    for r in rows:
        d = parse_day(r.get("Release date"))
        name = (r.get("Hardware name") or "").strip()
        v16 = num(r.get("Tensor-FP16/BF16 performance (FLOP/s)")) or num(r.get("FP16 (half precision) performance (FLOP/s)"))
        if not d or not name or not v16:
            continue
        out.append({"d": d, "label": name, "org": clean_org(r.get("Manufacturer", "")), "flops": v16,
                    "price": num(r.get("Release price (USD)"))})
    out.sort(key=lambda r: (r["d"], r["label"]))
    return out


def mark_records(points: list[dict], higher_is_better: bool = True) -> list[dict]:
    """Set frontier=True on points that beat every earlier point (ties on the same day count)."""
    best = None
    for p in sorted(points, key=lambda p: (p["d"], -p["v"] if higher_is_better else p["v"])):
        better = best is None or (p["v"] > best if higher_is_better else p["v"] < best)
        p["frontier"] = bool(better)
        if better:
            best = p["v"]
    return points


def build_hardware_performance(ctx: dict) -> dict:
    hw = _hw_rows(ctx["paths"])
    pts = mark_records([{"d": h["d"], "v": sig(h["flops"]), "label": h["label"], "org": h["org"]} for h in hw])
    pts = [{"d": p["d"], "v": p["v"], "label": p["label"], "org": p["org"], "frontier": p["frontier"]} for p in pts]
    pts.sort(key=lambda p: (p["d"], p["label"]))
    trend = fit_loglinear([p for p in pts if p["frontier"]], "2016-01-01", extend_from=last_day(pts),
                          method="log-linear OLS over record-setting chips (fastest 16-bit FLOP/s at release) since 2016")
    top = record(pts)
    return {
        "id": "hardware-performance",
        "title": "Speed of AI chips",
        "question": "How fast are the chips used to train and run AI getting?",
        "answer": (f"Peak 16-bit performance of the fastest AI chips has grown about {fmt_factor(trend['per_year'])} per "
                   f"year since 2016, doubling roughly every {trend['doubling_months']:.0f} months. The fastest chip "
                   f"in Epoch AI's data is the {top['label']} ({fmt_month(top['d'])}) at {fmt_sci(top['v'])} FLOP/s."),
        "unit": "FLOP/s", "axis_label": "Peak 16-bit performance per chip (FLOP/s)", "scale": "log", "format": "sci",
        "source": src_epoch_hardware(ctx["fetched"]),
        "points": pts, "series": [], "trend": trend, "milestones": [],
        "headline": {"value": fmt_factor(trend["per_year"]), "text": "faster AI chips every year (peak 16-bit FLOP/s)",
                     "latest": top},
        "notes": ("Dense tensor FP16/BF16 throughput where reported, otherwise plain FP16. Peak spec-sheet numbers; "
                  "real training uses 30–50% of peak. Lower-precision formats (FP8, FP4) are faster still and are not "
                  "shown, so this understates recent gains."),
    }


CONSUMER_CHIP = re.compile(r"GeForce|Quadro|TITAN|Radeon RX|\bRTX\b", re.I)


def build_hardware_price_performance(ctx: dict) -> dict:
    # Data-center AI chips only: consumer and workstation cards (GeForce, Quadro, RTX, Titan, Radeon RX) are
    # priced for a different market and would dominate a per-dollar chart.
    hw = [h for h in _hw_rows(ctx["paths"]) if h["price"] and not CONSUMER_CHIP.search(h["label"])]
    pts = mark_records([{"d": h["d"], "v": sig(h["flops"] / h["price"]), "label": h["label"], "org": h["org"]} for h in hw])
    pts = [{"d": p["d"], "v": p["v"], "label": p["label"], "org": p["org"], "frontier": p["frontier"]} for p in pts]
    pts.sort(key=lambda p: (p["d"], p["label"]))
    trend = fit_loglinear(pts, "2016-01-01", extend_from=last_day(pts),
                          method="log-linear OLS over all data-center AI chips with a launch price since 2016")
    top = record(pts)
    return {
        "id": "hardware-price-performance",
        "title": "AI compute per dollar",
        "question": "How much AI computing power does a dollar buy?",
        "answer": (f"Peak 16-bit compute per dollar of data-center AI chips has grown about {fmt_factor(trend['per_year'])} "
                   f"per year since 2016, doubling roughly every {trend['doubling_months'] / 12:.1f} years. The best "
                   f"value in Epoch AI's data is the {top['label']} ({fmt_month(top['d'])}) at {fmt_sci(top['v'])} "
                   "FLOP/s per dollar of launch price."),
        "unit": "FLOP/s per USD", "axis_label": "Peak 16-bit FLOP/s per dollar of launch price", "scale": "log",
        "format": "sci",
        "source": src_epoch_hardware(ctx["fetched"]),
        "points": pts, "series": [], "trend": trend, "milestones": [],
        "headline": {"value": fmt_factor(trend["per_year"]), "text": "more AI compute per dollar every year",
                     "latest": top},
        "notes": ("Epoch's launch or estimated unit prices for data-center chips (TPUs are not sold; Epoch estimates "
                  "their cost). Many chips have no price, and the fit is loose "
                  f"(r² {trend['r2']:.2f}). Not inflation-adjusted. Epoch's own estimate of AI chip performance per "
                  "dollar is 1.49× per year since 2023 (90% CI 1.36–1.66×)."),
    }


# --------------------------------------------------------------------------- Epoch AI benchmarks + ECI

BENCHMARKS = [  # (key, zip member, display name)
    ("gpqa-diamond", "gpqa_diamond.csv", "GPQA Diamond (PhD-level science)"),
    ("math-level-5", "math_level_5.csv", "MATH Level 5 (competition math)"),
    ("otis-mock-aime", "otis_mock_aime_2024_2025.csv", "OTIS Mock AIME 2024–2025 (olympiad qualifier math)"),
    ("swe-bench-verified", "swe_bench_verified.csv", "SWE-bench Verified (real software bugs)"),
    ("frontiermath", "frontiermath_tiers_1_3_v2.csv", "FrontierMath Tiers 1–3 (research-level math)"),
    ("frontiermath-tier-4", "frontiermath_tier_4_v2.csv", "FrontierMath Tier 4 (hardest research math)"),
]
HEADLINE_BENCHMARK = "frontiermath"
REASONING_ERA = "2024-09-12"  # OpenAI o1-preview, the first widely available reasoning model
VERSION_SUFFIX = re.compile(r"[-_](\d{4}-\d{2}-\d{2}|\d{8})(?=$|[_-])")


def _zip_text(path: Path, member_suffix: str) -> str:
    with zipfile.ZipFile(path) as z:
        names = [n for n in z.namelist() if n == member_suffix or n.endswith("/" + member_suffix)]
        if not names:
            raise SourceError(f"benchmark_data.zip: missing {member_suffix}")
        return z.read(names[0]).decode("utf-8-sig")


def _version_names(zpath: Path) -> dict[str, str]:
    """Map Epoch model-version ids (e.g. 'gpt-5-2025-08-07_high') to display names via the ECI input file."""
    try:
        rows = read_csv(_zip_text(zpath, "epoch_capabilities_index/processed_data_for_eci.csv"))
    except (SourceError, KeyError):
        return {}
    out: dict[str, str] = {}
    for r in rows:
        v, m = (r.get("model_version") or "").strip(), (r.get("Model") or "").strip()
        if v and m:
            out.setdefault(v, m)
    return out


def pretty_version(v: str, names: dict[str, str]) -> str:
    if v in names:
        return names[v]
    base, _, effort = v.partition("_")
    if base in names:
        return names[base]
    base = VERSION_SUFFIX.sub("", base)
    return base + (f" ({effort})" if effort else "")


def best_to_date(rows: list[dict], names: dict[str, str]) -> list[dict]:
    """Record-setting (best score so far) points from one benchmark CSV, as percentages."""
    best_by_model: dict[tuple, dict] = {}
    for r in rows:
        d = parse_day(r.get("Release date"))
        score = r.get("mean_score")
        try:
            s = float(score)
        except (TypeError, ValueError):
            continue
        if not d or not math.isfinite(s):
            continue
        label = pretty_version((r.get("Model version") or "").strip(), names)
        key = (d, label)
        if key not in best_by_model or s > best_by_model[key]["s"]:
            best_by_model[key] = {"d": d, "s": s, "label": label, "org": clean_org(r.get("Organization", ""))}
    pts = []
    best = -1.0
    for e in sorted(best_by_model.values(), key=lambda e: (e["d"], -e["s"], e["label"])):
        if e["s"] > best + 1e-12:
            best = e["s"]
            pts.append({"d": e["d"], "v": round(100 * e["s"], 1), "label": e["label"], "org": e["org"], "frontier": True})
    return pts


def build_benchmarks(ctx: dict) -> dict:
    zpath = ctx["paths"]["epoch_benchmarks"]
    names = _version_names(zpath)
    series = []
    for key, member, name in BENCHMARKS:
        pts = best_to_date(read_csv(_zip_text(zpath, member)), names)
        if len(pts) >= 2:
            series.append({"key": key, "name": name, "points": pts})
    if not series:
        raise SourceError("no benchmark series parsed")
    head = next((s for s in series if s["key"] == HEADLINE_BENCHMARK), series[0])
    hp = head["points"][-1]
    parts = [f"{s['name'].split(' (')[0]} {s['points'][-1]['v']:.0f}% ({s['points'][-1]['label']})" for s in series]
    return {
        "id": "benchmarks",
        "title": "Best AI scores on hard benchmarks",
        "question": "How close are AI models to maxing out the hardest tests?",
        "answer": ("Best scores so far in Epoch AI's own benchmark runs: " + "; ".join(parts) + ". Most of these tests "
                   "were near-impossible for AI when they launched and several are now close to saturated."),
        "unit": "%", "axis_label": "Best score to date (%)", "scale": "linear", "format": "pct",
        "source": src_epoch_benchmarks(ctx["fetched"]),
        "points": [], "series": series, "trend": None, "milestones": [],
        "headline": {"value": f"{hp['v']:.0f}%", "text": f"best score on {head['name']}",
                     "latest": {"label": hp["label"], "v": hp["v"], "d": hp["d"]}},
        "notes": ("Each point is a new best score, dated by the model's release (models are sometimes evaluated later). "
                  "Scores are from Epoch AI's own evaluations, not lab-reported numbers, so they can differ from "
                  "launch announcements. Values are percentages (0–100)."),
    }


def build_capabilities_index(ctx: dict) -> dict:
    rows = read_csv(_zip_text(ctx["paths"]["epoch_benchmarks"], "epoch_capabilities_index/eci_scores.csv"))
    pts = []
    for r in rows:
        d = parse_day(r.get("date"))
        try:
            v = float(r.get("eci"))
        except (TypeError, ValueError):
            continue
        name = (r.get("Display name") or r.get("Model") or "").strip()
        if d and name and math.isfinite(v):
            pts.append({"d": d, "v": round(v, 2), "label": name, "org": clean_org(r.get("Organization", ""))})
    if not pts:
        raise SourceError("eci_scores.csv: no rows")
    pts = mark_records(pts)
    pts = [{"d": p["d"], "v": p["v"], "label": p["label"], "org": p["org"], "frontier": p["frontier"]} for p in pts]
    pts.sort(key=lambda p: (p["d"], p["label"]))
    trend = fit_linear([p for p in pts if p["frontier"]], REASONING_ERA, extend_from=last_day(pts),
                       method="linear OLS over record-setting models since the first reasoning models (Sept 2024); "
                              "per_year = ECI points per year")
    top = record(pts)
    return {
        "id": "capabilities-index",
        "title": "Epoch Capabilities Index (ECI)",
        "question": "How fast is overall AI capability improving?",
        "answer": (f"Since the first reasoning models in September 2024, the best AI models have gained about "
                   f"{trend['per_year']:.0f} points per year on the Epoch Capabilities Index, which combines over 50 "
                   f"benchmarks into one scale (Claude 3.5 Sonnet = 130, GPT-5 = 150). The top score is "
                   f"{top['v']:.1f}, held by {top['label']} ({fmt_month(top['d'])})."),
        "unit": "ECI", "axis_label": "Epoch Capabilities Index", "scale": "linear", "format": "float",
        "source": src_epoch_eci(ctx["fetched"]),
        "points": pts, "series": [], "trend": trend, "milestones": [],
        "headline": {"value": f"+{trend['per_year']:.0f}", "text": "ECI points per year at the frontier",
                     "latest": top},
        "notes": ("ECI is a composite scale with no maximum; only differences are meaningful. Epoch notes that at "
                  "launch about 5 ECI points corresponded to a doubling of METR's time horizon. Scores are revised as "
                  "benchmarks are added. Epoch's own estimate is 14 points per year since September 2024 (90% CI "
                  "12–17); this fit uses only record-setting models."),
    }


# --------------------------------------------------------------------------- Epoch AI clusters / data centers

def build_clusters(ctx: dict) -> dict:
    paths = ctx["paths"]
    rows = read_csv(paths["epoch_clusters"])
    if not rows or "H100 equivalents" not in rows[0]:
        raise SourceError("gpu_clusters.csv: unexpected columns")
    cl = []
    for r in rows:
        d = parse_day(r.get("First Operational Date"))
        h = num(r.get("H100 equivalents"))
        if not d or not h:
            continue
        if str(r.get("Exclude", "")).strip().lower() == "true":
            continue
        cl.append({"d": d, "v": sig(h), "label": (r.get("Name") or "").strip(), "org": clean_org(r.get("Owner", ""))})
    cl_rec = [p for p in mark_records(cl) if p["frontier"] and p["d"] >= "2017-01-01"]

    owners = {}
    if "epoch_dc" in paths:
        for r in read_csv(paths["epoch_dc"]):
            owners[(r.get("Name") or "").strip()] = clean_org(r.get("Owner", ""))
    cutoff = ctx["fetched"]
    dc = []
    for r in read_csv(paths["epoch_dc_timelines"]):
        d = parse_day(r.get("Date"))
        h = num(r.get("H100 equivalents"))
        name = (r.get("Data center") or "").strip()
        if not d or not h or not name or d > cutoff:  # timelines include projected future buildouts
            continue
        dc.append({"d": d, "v": sig(h), "label": name, "org": owners.get(name, "")})
    dc_rec = [p for p in mark_records(dc) if p["frontier"]]

    def clean(ps):
        return [{"d": p["d"], "v": p["v"], "label": p["label"], "org": p["org"], "frontier": True}
                for p in sorted(ps, key=lambda p: (p["d"], p["label"]))]

    series = [{"key": "gpu-clusters", "name": "Largest GPU cluster to date (Epoch GPU clusters)", "points": clean(cl_rec)}]
    if dc_rec:
        series.append({"key": "data-centers", "name": "Largest AI data center to date (Epoch AI data centers)",
                       "points": clean(dc_rec)})
    allrec = clean(cl_rec + dc_rec)
    trend = fit_loglinear(clean(cl_rec), "2019-01-01", extend_from=last_day(allrec),
                          method="log-linear OLS over record-setting GPU clusters since 2019 (H100-equivalents)")
    top = record(allrec)
    return {
        "id": "clusters",
        "title": "Largest AI computing clusters",
        "question": "How big are the largest AI supercomputers and data centers?",
        "answer": (f"The largest AI computing clusters have grown about {fmt_factor(trend['per_year'])} per year since "
                   f"2019, doubling roughly every {trend['doubling_months']:.0f} months. The largest AI data center Epoch "
                   f"AI tracks, {top['label']}, holds about {fmt_big(top['v'])} H100-equivalent GPUs "
                   f"(as of {fmt_month(top['d'])})."),
        "unit": "H100-equivalents", "axis_label": "Compute capacity (H100-equivalent GPUs)", "scale": "log",
        "format": "int",
        "source": src_epoch_clusters(ctx["fetched"]),
        "points": [], "series": series, "trend": trend, "milestones": [],
        "headline": {"value": fmt_factor(trend["per_year"]), "text": "bigger record AI clusters every year",
                     "latest": top},
        "notes": ("GPU clusters are single systems by first operational date (Epoch's cluster list runs to mid-2025). "
                  "Data centers are whole sites, estimated by Epoch from satellite imagery and permits; operational "
                  "capacity only, no projected buildouts. The trend line is fitted to the cluster series. Epoch's own "
                  "analysis of leading AI supercomputers (2019–2025) found performance growing 2.5× per year."),
    }


# --------------------------------------------------------------------------- Epoch AI inference prices

PRICE_SERIES = [  # (key, benchmark, threshold model, display name)
    ("mmlu-gpt35", "MMLU", "GPT-3.5", "GPT-3.5-level general knowledge (MMLU ≥ 64.8%)"),
    ("mmlu-gpt4", "MMLU", "GPT-4-0314", "GPT-4-level general knowledge (MMLU ≥ 86%)"),
    ("gpqa-gpt4", "GPQA Diamond", "GPT-4-0314", "GPT-4-level PhD science questions (GPQA Diamond ≥ 33%)"),
    ("math500-gpt4t", "MATH-500", "GPT-4 Turbo", "GPT-4 Turbo-level math (MATH-500 ≥ 74%)"),
]
PRICE_HEADLINE = "gpqa-gpt4"


def build_inference_price(ctx: dict) -> dict:
    rows = read_csv(ctx["paths"]["epoch_prices"])
    if not rows or "USD per 1M Tokens" not in rows[0]:
        raise SourceError("lowest_price_models_data.csv: unexpected columns")
    series = []
    for key, bench, thr, name in PRICE_SERIES:
        pts = []
        for r in rows:
            if r.get("Benchmark") != bench or r.get("Threshold model") != thr:
                continue
            d, v = parse_day(r.get("Release Date")), num(r.get("USD per 1M Tokens"))
            if d and v:
                pts.append({"d": d, "v": sig(v), "label": (r.get("Model Name") or "").strip(), "org": "", "frontier": True})
        pts.sort(key=lambda p: (p["d"], p["v"]))
        if len(pts) >= 3:
            series.append({"key": key, "name": name, "points": pts})
    if not series:
        raise SourceError("no inference price series parsed")
    head = next((s for s in series if s["key"] == PRICE_HEADLINE), series[0])
    trend = fit_loglinear(head["points"], head["points"][0]["d"],
                          extend_from=last_day([p for s in series for p in s["points"]]),
                          method=f"log-linear OLS over the cheapest model meeting the threshold: {head['name']}")
    fall = 1 / trend["per_year"]
    first = head["points"][0]
    low = record(head["points"], lowest=True)
    last = next(p for p in head["points"] if p["d"] == low["d"] and p["label"] == low["label"])
    return {
        "id": "inference-price",
        "title": "Price of AI at a fixed capability level",
        "question": "How fast is AI getting cheaper to use?",
        "answer": (f"The price of getting GPT-4-level answers on PhD-level science questions fell about "
                   f"{fmt_factor(fall)} per year: from {fmt_usd(first['v'])} per million tokens ({first['label']}, "
                   f"{fmt_month(first['d'])}) to {fmt_usd(last['v'])} ({last['label']}, {fmt_month(last['d'])})."),
        "unit": "USD per 1M tokens", "axis_label": "Price per million tokens (USD)", "scale": "log", "format": "usd",
        "source": src_epoch_prices(ctx["fetched"]),
        "points": [], "series": series, "trend": trend, "milestones": [],
        "headline": {"value": fmt_factor(fall), "text": "cheaper per year for GPT-4-level answers",
                     "latest": {"label": last["label"], "v": last["v"], "d": last["d"]}},
        "notes": ("Each point is the cheapest model at that time scoring at or above the threshold. Epoch combined API "
                  "prices and scores from Artificial Analysis and its own data; the published series ends in early "
                  "2025. Epoch found rates from 9× to 900× per year depending on the task. The trend line is "
                  "fitted to the GPQA Diamond series."),
    }


# --------------------------------------------------------------------------- METR time horizons

METR_NAMES = {
    "gpt2": ("GPT-2", "OpenAI"), "davinci_002": ("GPT-3 (davinci-002)", "OpenAI"),
    "gpt_3_5_turbo_instruct": ("GPT-3.5 Turbo Instruct", "OpenAI"), "gpt_4": ("GPT-4", "OpenAI"),
    "gpt_4_1106_inspect": ("GPT-4 Turbo (Nov 2023)", "OpenAI"), "gpt_4_turbo_inspect": ("GPT-4 Turbo (Apr 2024)", "OpenAI"),
    "gpt_4o_inspect": ("GPT-4o", "OpenAI"), "o1_preview": ("o1-preview", "OpenAI"), "o1_inspect": ("o1", "OpenAI"),
    "o3_inspect": ("o3", "OpenAI"), "gpt_5_2025_08_07_inspect": ("GPT-5", "OpenAI"),
    "gpt_5_1_codex_max_inspect": ("GPT-5.1-Codex-Max", "OpenAI"), "gpt_5_2": ("GPT-5.2", "OpenAI"),
    "gpt_5_3_codex": ("GPT-5.3-Codex", "OpenAI"), "gpt_5_4": ("GPT-5.4", "OpenAI"),
    "claude_3_opus_inspect": ("Claude 3 Opus", "Anthropic"),
    "claude_3_5_sonnet_20240620_inspect": ("Claude 3.5 Sonnet (Jun 2024)", "Anthropic"),
    "claude_3_5_sonnet_20241022_inspect": ("Claude 3.5 Sonnet (Oct 2024)", "Anthropic"),
    "claude_3_7_sonnet_inspect": ("Claude 3.7 Sonnet", "Anthropic"), "claude_4_opus_inspect": ("Claude Opus 4", "Anthropic"),
    "claude_4_1_opus_inspect": ("Claude Opus 4.1", "Anthropic"), "claude_opus_4_5_inspect": ("Claude Opus 4.5", "Anthropic"),
    "claude_opus_4_6_inspect": ("Claude Opus 4.6", "Anthropic"),
    "claude_mythos_preview_early_inspect": ("Claude Mythos Preview (early)", "Anthropic"),
    "gemini_3_pro": ("Gemini 3 Pro", "Google DeepMind"), "gemini_3_1_pro": ("Gemini 3.1 Pro", "Google DeepMind"),
}
METR_MAX_RELIABLE_HOURS = 16.0
METR_TARGETS = [(8, "1 work-day (8 h)"), (40, "1 work-week (40 h)"), (167, "1 work-month (167 h)"),
                (2000, "1 work-year (2,000 h)")]


def _metr_name(key: str) -> tuple[str, str]:
    if key in METR_NAMES:
        return METR_NAMES[key]
    base = re.sub(r"_inspect$", "", key)
    org = ("Anthropic" if base.startswith("claude") else "Google DeepMind" if base.startswith("gemini")
           else "OpenAI" if base.startswith(("gpt", "o1", "o3", "o4", "davinci")) else "")
    words = base.replace("_", " ").split()
    return " ".join(w.upper() if w in ("gpt",) else w.capitalize() for w in words).replace("GPT ", "GPT-"), org


def build_metr(ctx: dict) -> dict:
    doc = yaml.safe_load(ctx["paths"]["metr"].read_text(encoding="utf-8"))
    results = (doc or {}).get("results") or {}
    if not results:
        raise SourceError("METR yaml: no results")
    pts = []
    for key, r in results.items():
        d = parse_day(r.get("release_date"))
        m = (r.get("metrics") or {}).get("p50_horizon_length") or {}
        est = m.get("estimate")
        if not d or not isinstance(est, (int, float)) or est <= 0:
            continue
        label, org = _metr_name(key)
        pts.append({"d": d, "v": sig(est / 60.0), "label": label, "org": org,
                    "frontier": bool((r.get("metrics") or {}).get("is_sota"))})
    pts.sort(key=lambda p: (p["d"], p["label"]))
    fit_pts = [p for p in pts if p["frontier"] and p["v"] <= METR_MAX_RELIABLE_HOURS]
    trend = fit_loglinear(fit_pts, "2023-01-01", extend_from=last_day(pts),
                          method="log-linear OLS over METR state-of-the-art models since 2023, excluding "
                                 "measurements above 16 h (as METR does)")
    published = (((doc.get("doubling_time_in_days") or {}).get("from_2023_on") or {}).get("point_estimate"))
    milestones = []
    for hours, lab in METR_TARGETS:
        eta = eta_for(trend, hours)
        if not eta:
            continue
        passed = eta < ctx["fetched"][:7]
        milestones.append({"label": lab, "v": hours, "eta": eta,
                           "note": "Trend line already passed this level" if passed else "If the trend holds"})
    top = record(pts)
    top_full = next(p for p in pts if p["label"] == top["label"] and p["d"] == top["d"])
    pub_txt = ""
    if isinstance(published, (int, float)):
        pub = f"{published / 30.44:.1f}"
        pub_txt = (", in line with METR's own estimate" if pub == f"{trend['doubling_months']:.1f}"
                   else f" (METR's own estimate: {pub} months)")
    return {
        "id": "metr-time-horizon",
        "title": "Length of tasks AI agents can complete",
        "question": "How long are the tasks AI agents can do on their own?",
        "answer": (f"In METR's tests the strongest AI agent so far is {top_full['org']}'s {top['label']}, released "
                   f"{fmt_month(top['d'])}: it succeeds half the time on software tasks that take human experts about "
                   f"{fmt_hours(top['v'])}. Since 2023 this time horizon "
                   f"has doubled about every {trend['doubling_months']:.1f} months{pub_txt}."),
        "unit": "hours", "axis_label": "Task length at 50% success (human expert hours)", "scale": "log",
        "format": "hours",
        "source": src_metr(ctx["fetched"]),
        "points": pts, "series": [], "trend": trend, "milestones": milestones,
        "headline": {"value": f"{trend['doubling_months']:.1f} months",
                     "text": "for the length of tasks AI agents can finish to double",
                     "latest": top},
        "notes": ("50% time horizon on METR's Time Horizon 1.1 software task suite. METR stopped updating this data in "
                  "September 2026 and calls measurements above 16 hours unreliable, so those are shown but left out "
                  "of the fit. Milestone dates extend the trend line and are not forecasts."),
    }


# --------------------------------------------------------------------------- legal AI
#
# legal-bench, legal-bar-exam and legal-hallucination are short tables of figures quoted from papers (with
# citations); they change only when someone edits them here, so they are dated by LEGAL_VERIFIED, the day the
# numbers were last checked against the sources. legal-hallucination-cases is counted from Damien Charlotin's
# AI Hallucination Cases Database (CC BY 4.0), downloaded on every run.

LEGAL_VERIFIED = "2026-12-11"
CITED = ("CC BY 4.0 papers; cited vendor figures", CC_BY[1])

# LegalBench paper (arXiv:2308.11462, CC BY 4.0), Table 2: average task score per reasoning category.
# Results retrieved May-Aug 2023. (model, developer, issue, rule, conclusion, interpretation, rhetorical)
LEGALBENCH_DATE = "2023-08-20"
LEGALBENCH_2023 = [
    ("GPT-4", "OpenAI", 82.9, 59.2, 89.9, 75.2, 79.4),
    ("GPT-3.5 (text-davinci-003)", "OpenAI", 60.9, 46.3, 78.0, 72.6, 66.7),
    ("Claude 1 (v1.3)", "Anthropic", 58.1, 57.7, 79.5, 67.4, 68.9),
    ("Flan-T5-XXL (11B)", "Google", 66.0, 36.0, 63.3, 64.4, 70.7),
    ("LLaMA-2-13B", "Meta", 50.2, 37.7, 59.3, 50.9, 54.9),
    ("OPT-13B", "Meta", 52.9, 28.4, 45.0, 45.1, 43.2),
    ("Vicuna-13B-16k", "LMSYS", 34.3, 29.4, 34.9, 40.0, 30.1),
    ("WizardLM-13B", "WizardLM", 24.1, 38.0, 62.6, 50.9, 59.8),
    ("BLOOM-7B", "BigScience", 50.6, 24.1, 47.2, 42.8, 40.7),
    ("Falcon-7B-Instruct", "TII", 51.3, 25.0, 52.9, 46.3, 44.2),
    ("INCITE-7B-Base", "Together", 50.1, 36.2, 47.0, 46.6, 40.9),
    ("INCITE-7B-Instruct", "Together", 54.9, 35.6, 52.9, 54.5, 45.1),
    ("LLaMA-2-7B", "Meta", 50.2, 33.7, 55.9, 47.7, 47.7),
    ("MPT-7B-8k-Instruct", "MosaicML", 54.3, 25.9, 48.9, 42.1, 44.3),
    ("OPT-6.7B", "Meta", 52.4, 23.1, 46.3, 48.9, 42.2),
    ("Vicuna-7B-16k", "LMSYS", 3.9, 14.0, 35.6, 28.1, 14.0),
    ("BLOOM-3B", "BigScience", 47.4, 20.6, 45.0, 45.0, 36.4),
    ("Flan-T5-XL (3B)", "Google", 56.8, 31.7, 52.1, 51.4, 67.4),
    ("INCITE-3B-Instruct", "Together", 51.1, 26.9, 47.4, 49.6, 40.2),
    ("OPT-2.7B", "Meta", 53.7, 22.2, 46.0, 44.4, 39.8),
]
LEGALBENCH_CATEGORIES = ["issue-spotting", "rule-recall", "rule-conclusion", "interpretation",
                         "rhetorical-understanding"]

# Multistate Bar Exam (MBE, the multiple-choice part of the US bar exam): share of questions answered correctly,
# dated when the result was published. (date, model, developer, accuracy %, source)
MBE_HUMAN_AVERAGE = 68.0   # NCBE-reported average of human test-takers, as given by Katz et al. (2024)
MBE_RESULTS = [
    ("2022-12-29", "GPT-3.5 (text-davinci-003)", "OpenAI", 50.3, "Bommarito & Katz"),
    ("2023-03-15", "ChatGPT (chat-davinci-003-alpha)", "OpenAI", 49.2, "Katz et al."),
    ("2023-03-15", "GPT-4", "OpenAI", 75.7, "Katz et al."),
    ("2023-07-11", "Claude 1.3", "Anthropic", 73.0, "Anthropic"),
    ("2023-07-11", "Claude 2", "Anthropic", 76.5, "Anthropic"),
]

# Share of answers containing a hallucination, from two Stanford-led studies (both arXiv, CC BY 4.0).
# (date of the paper version used, system, developer, rate %, study)
HALLUCINATION_RATES = [
    ("2024-05-30", "Lexis+ AI", "LexisNexis", 17, "magesh"),
    ("2024-05-30", "Westlaw AI-Assisted Research", "Thomson Reuters", 33, "magesh"),
    ("2024-05-30", "Ask Practical Law AI", "Thomson Reuters", 17, "magesh"),
    ("2024-05-30", "GPT-4 Turbo (Apr 2024), same legal research questions", "OpenAI", 43, "magesh"),
    ("2024-06-21", "GPT-4 Turbo (Nov 2023), federal case questions", "OpenAI", 58, "dahl"),
    ("2024-06-21", "GPT-3.5 Turbo, federal case questions", "OpenAI", 69, "dahl"),
    ("2024-06-21", "PaLM 2, federal case questions", "Google", 72, "dahl"),
    ("2024-06-21", "Llama 2 13B Chat, federal case questions", "Meta", 88, "dahl"),
]
LEGAL_TOOLS = {"magesh"}

CASES_FIT = ("2024-01", "2025-12")   # fit window for the monthly count of AI-hallucination decisions (see notes)


def src_legalbench(fetched: str) -> dict:
    return _source("Guha et al., LegalBench (2023)", "LegalBench paper, Table 2 (average score by reasoning category)",
                   "https://arxiv.org/abs/2308.11462",
                   "Neel Guha, Julian Nyarko, Daniel E. Ho, Christopher Ré et al., 'LegalBench: A Collaboratively Built "
                   "Benchmark for Measuring Legal Reasoning in Large Language Models', arXiv:2308.11462 (2023), "
                   f"licensed CC BY 4.0. Figures checked {fetched}. Accessed {fetched}.")


def src_bar_exam(fetched: str) -> dict:
    return _source("Katz et al. (2024); Bommarito & Katz (2022); Anthropic (2023)",
                   "Published Multistate Bar Exam (MBE) results",
                   "https://pmc.ncbi.nlm.nih.gov/articles/PMC10894685/",
                   "Daniel Martin Katz, Michael James Bommarito, Shang Gao and Pablo Arredondo, 'GPT-4 passes the bar "
                   "exam', Phil. Trans. R. Soc. A 382(2270): 20230254 (2024), doi:10.1098/rsta.2023.0254, CC BY 4.0; "
                   "Michael Bommarito II and Daniel Martin Katz, 'GPT Takes the Bar Exam', arXiv:2212.14402 (2022), "
                   "CC BY 4.0; Anthropic, 'Claude 2' (11 July 2023), https://www.anthropic.com/news/claude-2; Eric "
                   "Martínez, 'Re-evaluating GPT-4's bar exam performance', Artificial Intelligence and Law 33: 581-604 "
                   f"(2025), doi:10.1007/s10506-024-09396-9, CC BY 4.0. Accessed {fetched}.", license=CITED)


def src_hallucination(fetched: str) -> dict:
    return _source("Dahl et al. (2024); Magesh et al. (2024)", "Published legal hallucination rates",
                   "https://arxiv.org/abs/2405.20362",
                   "Matthew Dahl, Varun Magesh, Mirac Suzgun and Daniel E. Ho, 'Large Legal Fictions: Profiling Legal "
                   "Hallucinations in Large Language Models', Journal of Legal Analysis 16(1): 64-93 (2024), "
                   "arXiv:2401.01301v2, figure 1, CC BY 4.0; Varun Magesh, Faiz Surani, Matthew Dahl, Mirac Suzgun, "
                   "Christopher D. Manning and Daniel E. Ho, 'Hallucination-Free? Assessing the Reliability of Leading "
                   "AI Legal Research Tools', arXiv:2405.20362 (manuscript of 3 June 2024), figure 4, CC BY 4.0. "
                   f"Accessed {fetched}.")


def src_charlotin(fetched: str) -> dict:
    return _source("Damien Charlotin", "AI Hallucination Cases Database", "https://www.damiencharlotin.com/hallucinations/",
                   "AI Hallucination Cases Database, Damien Charlotin, https://www.damiencharlotin.com/hallucinations/ "
                   f"(CSV download), licensed CC BY 4.0. Accessed {fetched}.")


def build_legal_bench(ctx: dict) -> dict:
    pts = []
    for label, org, *cats in LEGALBENCH_2023:
        pts.append({"d": LEGALBENCH_DATE, "v": round(sum(cats) / len(cats), 1), "label": label, "org": org,
                    "frontier": False})
    pts.sort(key=lambda p: (-p["v"], p["label"]))
    by = {r[0]: r for r in LEGALBENCH_2023}
    top = pts[0]
    top_row = by[top["label"]]
    best_cats = all(top_row[2 + i] == max(r[2 + i] for r in LEGALBENCH_2023) for i in range(5))
    commercial = {"GPT-4", "GPT-3.5 (text-davinci-003)", "Claude 1 (v1.3)"}
    best_open = next(p for p in pts if p["label"] not in commercial)
    g35 = next(p for p in pts if p["label"].startswith("GPT-3.5"))
    c1 = next(p for p in pts if p["label"].startswith("Claude 1"))
    cat_txt = ", ".join(f"{n} {v:g}" for n, v in zip(LEGALBENCH_CATEGORIES, top_row[2:]))
    return {
        "id": "legal-bench", "group": "legal",
        "title": "LegalBench: legal reasoning scores",
        "question": "How well do AI models reason about law?",
        "answer": (f"In LegalBench's 2023 tests of 20 models, {top['label']} scored best"
                   + (" in all five automatically scored kinds of legal reasoning" if best_cats else "")
                   + f", averaging {top['v']:g} out of 100 ({cat_txt}). The best open model tested, "
                   f"{best_open['label']}, averaged {best_open['v']:g}, against {g35['v']:g} for GPT-3.5 and "
                   f"{c1['v']:g} for Claude 1. No openly licensed LegalBench results for newer models were "
                   "available to republish."),
        "unit": "score", "axis_label": "Average score across five LegalBench reasoning categories (0-100)",
        "scale": "linear", "format": "pct",
        "source": src_legalbench(ctx["fetched"]),
        "points": pts, "series": [], "trend": None, "milestones": [],
        "headline": {"value": f"{top['v']:g}%",
                     "text": f"average LegalBench score for {top['label']}, the best of 20 models tested in 2023",
                     "latest": {"label": top["label"], "v": top["v"], "d": top["d"]}},
        "notes": ("LegalBench is 162 legal reasoning tasks, covering six types of legal reasoning, designed by legal "
                  "professionals. The paper reports each model's average task score (balanced accuracy, or F1 for "
                  "extraction tasks) in the five automatically scored reasoning "
                  "categories; the value charted is our unweighted mean of those five averages, since the paper "
                  "gives no single overall score. All 20 models were run between May and August 2023, so every point "
                  "carries the paper's date; open models were limited to 13B parameters or fewer. Rule-application "
                  "tasks were graded by hand for the three commercial models only (GPT-4: 82.2% correct) and are not "
                  "in the average. Vals AI runs LegalBench on current models, but its site does not license reuse, "
                  "so those scores are not reproduced here."),
    }


def build_legal_bar_exam(ctx: dict) -> dict:
    pts = mark_records([{"d": d, "v": v, "label": label, "org": org} for d, label, org, v, _ in MBE_RESULTS])
    pts = [{"d": p["d"], "v": p["v"], "label": p["label"], "org": p["org"], "frontier": p["frontier"]}
           for p in sorted(pts, key=lambda p: (p["d"], p["label"]))]
    first_above = next(p for p in pts if p["v"] > MBE_HUMAN_AVERAGE)
    gpt4 = next(p for p in pts if p["label"] == "GPT-4")
    gpt35 = pts[0]
    return {
        "id": "legal-bar-exam", "group": "legal",
        "title": "AI on the bar exam",
        "question": "Can AI pass the bar exam?",
        "answer": (f"On the multiple-choice part of the US bar exam (the MBE), {gpt35['label']} answered "
                   f"{gpt35['v']:g}% of practice questions correctly in December 2022, below the "
                   f"{MBE_HUMAN_AVERAGE:g}% average of human test-takers. In March 2023 GPT-4 scored {gpt4['v']:g}%, "
                   "and its whole Uniform Bar Exam score of about 297 was above the passing mark in every state that "
                   "uses the exam. A 2024 re-analysis put that score near the 48th percentile of test-takers who "
                   "passed (15th on the essays), well below the 90th-percentile figure OpenAI reported."),
        "unit": "%", "axis_label": "Multistate Bar Exam questions answered correctly (%)",
        "scale": "linear", "format": "pct",
        "source": src_bar_exam(ctx["fetched"]),
        "points": pts, "series": [], "trend": None,
        "milestones": [{"label": f"Average human test-taker ({MBE_HUMAN_AVERAGE:g}%)", "v": MBE_HUMAN_AVERAGE,
                        "eta": first_above["d"][:7],
                        "note": f"NCBE-reported average; first passed by {first_above['label']} in this data"}],
        "headline": {"value": f"{gpt4['v']:g}%",
                     "text": (f"of multiple-choice bar exam questions answered correctly by GPT-4 in 2023, against a "
                              f"{MBE_HUMAN_AVERAGE:g}% human average"),
                     "latest": {"label": gpt4["label"], "v": gpt4["v"], "d": gpt4["d"]}},
        "notes": ("MBE = Multistate Bar Examination, the 200-question multiple-choice section of the bar exam; random "
                  "guessing scores 25%. Points are dated when the result was published. The OpenAI models were tested "
                  "by Daniel Martin Katz and colleagues on NCBE practice questions; GPT-3.5's 50.3% is with the best "
                  "prompt and settings in their December 2022 paper (averaged over runs, the 2024 paper reports 45.1% for the "
                  "same model). The Claude figures are Anthropic's own report for 'the multiple choice section of the "
                  "Bar exam' and its questions were not published, so they are not strictly comparable. GPT-4's "
                  "about-297 UBE score and the percentile estimates are from Katz et al. and from Eric Martínez's "
                  "re-analysis. We found no openly licensed, comparable MBE results for models released after "
                  "mid-2023."),
    }


def build_legal_hallucination(ctx: dict) -> dict:
    rows = sorted(HALLUCINATION_RATES, key=lambda r: (r[0], r[3], r[1]))
    study_name = {"magesh": "Magesh et al. 2024 · legal research tools", "dahl": "Dahl et al. 2024 · general models"}
    pts = [{"d": d, "v": float(v), "label": label, "org": org, "frontier": False, "study": study_name[st]}
           for d, label, org, v, st in rows]
    tools = [p for r, p in zip(rows, pts) if r[4] in LEGAL_TOOLS and r[2] != "OpenAI"]
    chat = [p for r, p in zip(rows, pts) if r[4] not in LEGAL_TOOLS]
    gpt_same = next(p for p in pts if "same legal research questions" in p["label"])
    lo, hi = min(p["v"] for p in tools), max(p["v"] for p in tools)
    order = {r[1]: i for i, r in enumerate(HALLUCINATION_RATES)}
    best = min(tools, key=lambda p: (p["v"], order[p["label"]]))
    chat_lo, chat_hi = min(chat, key=lambda p: p["v"]), max(chat, key=lambda p: p["v"])
    short = lambda p: p["label"].split(",")[0].split(" (")[0]   # noqa: E731
    return {
        "id": "legal-hallucination", "group": "legal",
        "title": "How often AI gets the law wrong",
        "question": "How often do AI tools make up legal facts?",
        "answer": (f"Asked direct, checkable questions about real US federal court cases, general AI models tested in a "
                   f"2024 study gave wrong answers {chat_lo['v']:g}% ({short(chat_lo)}) to {chat_hi['v']:g}% "
                   f"({short(chat_hi)}) of the time. Legal research tools that look up real sources did better but "
                   f"were not hallucination-free: in a separate 2024 Stanford test they hallucinated on {lo:g}% to "
                   f"{hi:g}% of queries, against {gpt_same['v']:g}% for GPT-4 Turbo on the same questions."),
        "unit": "%", "axis_label": "Answers containing a hallucination (%)",
        "scale": "linear", "format": "pct",
        "source": src_hallucination(ctx["fetched"]),
        "points": pts, "series": [], "trend": None, "milestones": [],
        "headline": {"value": f"{lo:g}–{hi:g}%",
                     "text": "of answers from leading AI legal research tools contained a hallucination (2024)",
                     "latest": {"label": best["label"], "v": best["v"], "d": best["d"]}},
        "notes": ("Two studies with different questions, so compare systems within a study. Dahl et al. asked four "
                  "language models questions with known answers about randomly chosen US federal cases (does the "
                  "case exist, which court decided it, who wrote the majority opinion and so on); the rate is the "
                  "share of answers that were wrong, pooled over all these reference-based tasks (figure 1; the GPT-4 "
                  "Turbo model was gpt-4-1106-preview). Magesh et al. put 202 legal research queries to three "
                  "commercial tools that retrieve real sources and to GPT-4 Turbo (gpt-4-turbo-2024-04-09); a "
                  "response counts as hallucinated if it contains incorrect information or falsely claims that a "
                  "source supports it (figure 4). Ask Practical Law AI gave many incomplete answers (refusals or "
                  "unsupported answers), so it was accurate on only 20% of queries, against 65% for Lexis+ AI, 42% "
                  "for Westlaw and 49% for GPT-4 Turbo. Points are dated by the paper version used; the vendors' "
                  "tools have changed since."),
    }


def build_legal_hallucination_cases(ctx: dict) -> dict:
    rows = read_csv(ctx["paths"]["charlotin_cases"])
    by_month: dict[str, int] = {}
    total = lawyers = pro_se = usa = 0
    for r in rows:
        d = parse_day(r.get("Date"))
        if not d:
            continue
        total += 1
        by_month[d[:7]] = by_month.get(d[:7], 0) + 1
        party = (r.get("Party(ies)") or "").lower()
        lawyers += "lawyer" in party
        pro_se += "pro se" in party
        usa += (r.get("State(s)") or "").strip() == "USA"
    if total < 100:
        raise SourceError(f"charlotin_cases: only {total} dated rows")
    current = ctx["fetched"][:7]   # the running month is partial: leave it out of the monthly points
    months = sorted(m for m in by_month if m < current)
    first, last = months[0], months[-1]
    empty, y, mo = [], int(first[:4]), int(first[5:])
    while f"{y:04d}-{mo:02d}" <= last:
        if f"{y:04d}-{mo:02d}" not in by_month:
            empty.append(f"{y:04d}-{mo:02d}")
        y, mo = (y + 1, 1) if mo == 12 else (y, mo + 1)
    pts = [{"d": m, "v": by_month[m], "label": "Court decisions", "org": "", "frontier": False} for m in months]
    fit = [{"d": f"{p['d']}-15", "v": p["v"]} for p in pts if CASES_FIT[0] <= p["d"] <= CASES_FIT[1]]
    trend = None
    if len(fit) >= 6:
        trend = fit_loglinear(fit, f"{CASES_FIT[0]}-01", extend_years=0.0, end=f"{CASES_FIT[1]}-31",
                              method=(f"log-linear OLS over monthly counts {fmt_month(CASES_FIT[0] + '-01')} to "
                                      f"{fmt_month(CASES_FIT[1] + '-01')}, drawn over that window only "
                                      "(not extended)"))
        trend["from"], trend["to"] = CASES_FIT[0], trend["to"][:7]   # monthly data: month precision
    peak = max(pts, key=lambda p: (p["v"], p["d"]))
    last12 = pts[-12:]
    avg12 = sum(p["v"] for p in last12) / len(last12)
    y2024 = [p["v"] for p in pts if p["d"].startswith("2024-")]
    growth = (f"Through 2024 and 2025 the monthly count grew about {fmt_factor(trend['per_year'])} a year, "
              f"doubling every {trend['doubling_months']:.1f} months. " if trend else "")
    pct = lambda n: f"{100 * n / total:.0f}%"   # noqa: E731
    return {
        "id": "legal-hallucination-cases", "group": "legal",
        "title": "Court decisions about AI-hallucinated citations",
        "question": "How often are lawyers and litigants caught filing made-up AI citations?",
        "answer": (f"Damien Charlotin's database lists {total:,} court and tribunal decisions in cases where generative "
                   f"AI produced hallucinated content, most often citations to cases that do not exist; the first is "
                   f"from {fmt_month(first + '-01')}. {growth}"
                   f"In the 12 months to {fmt_month(last + '-01')} there were about {avg12:.0f} a month"
                   + (f", against {sum(y2024) / 12:.0f} a month in 2024" if len(y2024) == 12 else "")
                   + f". In {pct(pro_se)} of the decisions the material came from people representing themselves and "
                   f"in {pct(lawyers)} from lawyers; {pct(usa)} are from US courts."),
        "unit": "decisions", "axis_label": "Court decisions per month", "scale": "log", "format": "int",
        "source": src_charlotin(ctx["fetched"]),
        "points": pts, "series": [], "trend": trend, "milestones": [],
        "headline": {"value": f"{total:,}",
                     "text": "court decisions so far in cases where AI produced hallucinated content, mostly fake citations",
                     "latest": {"label": "Busiest month", "v": peak["v"], "d": peak["d"]}},
        "notes": ("Counts decisions in Damien Charlotin's AI Hallucination Cases Database by decision month, worldwide. "
                  "The database covers decisions where a court or tribunal found, or implied, that a party relied on "
                  "hallucinated material (fabricated cases, false quotes, misrepresented authority), plus a few where "
                  "AI use was alleged but not confirmed; it does not count every fake citation filed. "
                  + ("The monthly count rose steadily through 2024 and 2025, the window used for the trend. "
                     if trend and trend["r2"] >= 0.8 and trend["per_year"] > 1 else "")
                  + "Cases are added "
                  "as they are found, so the most recent months will rise, and the current month is left out. "
                  + (f"Months with no decision ({', '.join(fmt_month(m + '-01') for m in empty)}) cannot be shown "
                     "on the log scale. " if empty else "")
                  + "The trend line covers only the fit window and is not a forecast."),
    }

# --------------------------------------------------------------------------- registry + writing

METRICS = [  # display order: (id, builder, required sources, optional sources)
    ("metr-time-horizon", build_metr, ["metr"], []),
    ("capabilities-index", build_capabilities_index, ["epoch_benchmarks"], []),
    ("benchmarks", build_benchmarks, ["epoch_benchmarks"], []),
    ("training-compute", build_training_compute, ["epoch_notable"], ["epoch_frontier"]),
    ("training-data", build_training_data, ["epoch_notable"], ["epoch_frontier"]),
    ("parameters", build_parameters, ["epoch_notable"], ["epoch_frontier"]),
    ("training-cost", build_training_cost, ["epoch_notable"], ["epoch_frontier"]),
    ("clusters", build_clusters, ["epoch_clusters", "epoch_dc_timelines"], ["epoch_dc"]),
    ("hardware-performance", build_hardware_performance, ["epoch_hardware"], []),
    ("hardware-price-performance", build_hardware_price_performance, ["epoch_hardware"], []),
    ("inference-price", build_inference_price, ["epoch_prices"], []),
    # legal group (charted on /benchmarks/); curated tables need no download
    ("legal-bench", build_legal_bench, [], []),
    ("legal-bar-exam", build_legal_bar_exam, [], []),
    ("legal-hallucination", build_legal_hallucination, [], []),
    ("legal-hallucination-cases", build_legal_hallucination_cases, ["charlotin_cases"], []),
]
METRIC_IDS = [m[0] for m in METRICS]
GROUPS = ("general", "legal")
CONTRACT_KEYS = ["id", "group", "title", "question", "answer", "unit", "axis_label", "scale", "format", "source", "fetched",
                 "points", "series", "trend", "milestones", "headline", "notes"]
MAX_BYTES = 400_000


def group_of(mid: str) -> str:
    return "legal" if mid.startswith("legal-") else "general"


def finalize(doc: dict, fetched: str) -> dict:
    """Order keys per the contract, drop private trend fields, validate."""
    doc = dict(doc)
    doc["group"] = doc.get("group") or group_of(doc["id"])
    doc["fetched"] = fetched
    doc["trend"] = public_trend(doc.get("trend"))
    out = {k: doc.get(k) for k in CONTRACT_KEYS}
    validate(out)
    return out


def validate(doc: dict) -> None:
    missing = [k for k in CONTRACT_KEYS if k not in doc]
    if missing:
        raise ValueError(f"{doc.get('id')}: missing keys {missing}")
    if doc["group"] not in GROUPS:
        raise ValueError(f"{doc['id']}: bad group {doc['group']!r}")
    if doc["scale"] not in ("log", "linear"):
        raise ValueError(f"{doc['id']}: bad scale")
    if doc["format"] not in ("sci", "pct", "usd", "hours", "int", "float"):
        raise ValueError(f"{doc['id']}: bad format")
    n = len(doc["points"]) + sum(len(s["points"]) for s in doc["series"])
    if n == 0:
        raise ValueError(f"{doc['id']}: no points")
    for p in doc["points"] + [p for s in doc["series"] for p in s["points"]]:
        if not point_day(p["d"]) or not isinstance(p["v"], (int, float)) or not math.isfinite(p["v"]):
            raise ValueError(f"{doc['id']}: bad point {p}")
        if doc["scale"] == "log" and p["v"] <= 0:
            raise ValueError(f"{doc['id']}: non-positive value on log scale {p}")


def _inline(o) -> bool:
    if isinstance(o, dict):
        return all(not isinstance(v, (dict, list)) or (isinstance(v, dict) and _inline(v) and len(v) <= 4)
                   for v in o.values())
    if isinstance(o, list):
        return all(not isinstance(v, (dict, list)) or (isinstance(v, list) and _inline(v)) for v in o)
    return True


def dumps(o, level: int = 0) -> str:
    """Pretty JSON with one point per line (stable, diff-friendly, compact)."""
    pad, pad1 = "  " * level, "  " * (level + 1)
    if isinstance(o, dict):
        if not o:
            return "{}"
        if level > 0 and _inline(o):
            return json.dumps(o, ensure_ascii=False, separators=(", ", ": "))
        items = [f"{pad1}{json.dumps(k, ensure_ascii=False)}: {dumps(v, level + 1)}" for k, v in o.items()]
        return "{\n" + ",\n".join(items) + "\n" + pad + "}"
    if isinstance(o, list):
        if not o:
            return "[]"
        if _inline(o) and len(json.dumps(o)) < 120:
            return json.dumps(o, ensure_ascii=False, separators=(", ", ": "))
        return "[\n" + ",\n".join(pad1 + dumps(v, level + 1) for v in o) + "\n" + pad + "]"
    return json.dumps(o, ensure_ascii=False)


def _comparable(doc: dict) -> dict:
    d = json.loads(json.dumps(doc))
    d.pop("fetched", None)
    if isinstance(d.get("source"), dict):
        d["source"]["citation"] = re.sub(r"Accessed [^.]*\.", "Accessed .", d["source"].get("citation", ""))
    return d


def write_metric(doc: dict) -> str:
    """Write data/metrics/<id>.json unless only the fetched date changed. Returns 'written' | 'unchanged'."""
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUT_DIR / f"{doc['id']}.json"
    text = dumps(doc) + "\n"
    if len(text.encode("utf-8")) > MAX_BYTES:
        raise ValueError(f"{doc['id']}: {len(text)} bytes exceeds {MAX_BYTES}")
    if path.exists():
        try:
            old = json.loads(path.read_text(encoding="utf-8"))
            if _comparable(old) == _comparable(doc):
                return "unchanged"
        except json.JSONDecodeError:
            pass
    tmp = path.with_suffix(".json.part")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)
    return "written"


def write_index() -> list[dict]:
    """index.json lists every metric file on disk, in display order: the general group, then the legal group."""
    items = []
    for mid in METRIC_IDS:
        p = OUT_DIR / f"{mid}.json"
        if not p.exists():
            continue
        d = json.loads(p.read_text(encoding="utf-8"))
        items.append({"id": d["id"], "group": d.get("group") or group_of(d["id"]), "title": d["title"],
                      "question": d["question"], "headline": d["headline"]})
    text = dumps(items) + "\n"
    path = OUT_DIR / "index.json"
    if not path.exists() or path.read_text(encoding="utf-8") != text:
        path.write_text(text, encoding="utf-8")
    return items


def run(only: list[str] | None = None, offline: bool = False) -> dict[str, str]:
    """Build the selected metrics. Returns {id: 'written' | 'unchanged' | 'failed: ...'}."""
    selected = [m for m in METRICS if not only or m[0] in only]
    keys = sorted({k for m in selected for k in m[2] + m[3]})
    paths, fetched, errors = get_sources(keys, offline)
    for k, e in errors.items():
        print(f"WARNING source {k}: {e}", file=sys.stderr)
    status: dict[str, str] = {}
    for mid, builder, required, optional in selected:
        lacking = [k for k in required if k not in paths]
        if lacking:
            status[mid] = f"failed: source unavailable ({', '.join(lacking)}); kept last file"
            continue
        day = max((fetched[k] for k in required), default=LEGAL_VERIFIED)   # curated tables: day last checked
        try:
            doc = finalize(builder({"paths": paths, "fetched": day}), day)
            status[mid] = write_metric(doc)
        except Exception as e:  # noqa: BLE001 - one bad source must not stop the others
            status[mid] = f"failed: {type(e).__name__}: {e}; kept last file"
    write_index()
    return status


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--only", default="", help="comma-separated metric ids: " + ",".join(METRIC_IDS))
    ap.add_argument("--offline", action="store_true", help="re-normalize from cached raw downloads")
    ap.add_argument("--strict", action="store_true", help="exit 1 if any metric failed")
    a = ap.parse_args(argv)
    only = [s.strip() for s in a.only.split(",") if s.strip()]
    unknown = [s for s in only if s not in METRIC_IDS]
    if unknown:
        ap.error(f"unknown metric id(s): {', '.join(unknown)}")
    t0 = time.monotonic()
    status = run(only or None, offline=a.offline)
    failed = 0
    for mid, st in status.items():
        if st.startswith("failed"):
            failed += 1
            print(f"WARNING {mid}: {st}", file=sys.stderr)
        else:
            print(f"{mid}: {st}")
    print(f"metrics: {len(status) - failed} ok, {failed} failed in {time.monotonic() - t0:.1f}s")
    return 1 if (a.strict and failed) else 0


if __name__ == "__main__":
    sys.exit(main())
