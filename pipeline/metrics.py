"""Superintelligence / AI-growth metrics: fetch open datasets, normalize, fit trends.

Usage:
    python -m pipeline.metrics                 # download sources, rebuild every metric
    python -m pipeline.metrics --only training-compute,metr-time-horizon
    python -m pipeline.metrics --offline       # re-normalize from data/cache/metrics_raw/
    python -m pipeline.metrics --strict        # exit 1 if any metric failed (default: warn only)

Raw downloads go to data/cache/metrics_raw/ (gitignored). One normalized JSON per metric is
written to data/metrics/<id>.json (committed), plus data/metrics/index.json (display order).
data/metrics/milestones.json is a hand-curated timeline; this script never writes it.

Every source is openly licensed for republishing with attribution (CC BY 4.0); the license and
the citation are recorded in each file. Rules:
  * stdlib + pyyaml only; the log-linear OLS trend fit is written out by hand below.
  * If a source fails to download or parse, the last committed JSON is kept and a warning is
    printed. A metric with no points is never written.
  * Deterministic: the same raw files give byte-identical output. A file is only rewritten when
    something other than its "fetched" date changed, so weekly runs don't create noise commits.

File contract (the site's chart front end reads these keys):
  id, title, question, answer, unit, axis_label, scale ("log"|"linear"),
  format ("sci"|"pct"|"usd"|"hours"|"int"|"float"), source{name, dataset, url, license,
  license_url, citation}, fetched (YYYY-MM-DD), points[{d, v, label, org, frontier}],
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
}


def _source(name: str, dataset: str, url: str, citation: str) -> dict:
    return {"name": name, "dataset": dataset, "url": url, "license": CC_BY[0],
            "license_url": CC_BY[1], "citation": citation}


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
]
METRIC_IDS = [m[0] for m in METRICS]
CONTRACT_KEYS = ["id", "title", "question", "answer", "unit", "axis_label", "scale", "format", "source", "fetched",
                 "points", "series", "trend", "milestones", "headline", "notes"]
MAX_BYTES = 400_000


def finalize(doc: dict, fetched: str) -> dict:
    """Order keys per the contract, drop private trend fields, validate."""
    doc = dict(doc)
    doc["fetched"] = fetched
    doc["trend"] = public_trend(doc.get("trend"))
    out = {k: doc.get(k) for k in CONTRACT_KEYS}
    validate(out)
    return out


def validate(doc: dict) -> None:
    missing = [k for k in CONTRACT_KEYS if k not in doc]
    if missing:
        raise ValueError(f"{doc.get('id')}: missing keys {missing}")
    if doc["scale"] not in ("log", "linear"):
        raise ValueError(f"{doc['id']}: bad scale")
    if doc["format"] not in ("sci", "pct", "usd", "hours", "int", "float"):
        raise ValueError(f"{doc['id']}: bad format")
    n = len(doc["points"]) + sum(len(s["points"]) for s in doc["series"])
    if n == 0:
        raise ValueError(f"{doc['id']}: no points")
    for p in doc["points"] + [p for s in doc["series"] for p in s["points"]]:
        if not parse_day(p["d"]) or not isinstance(p["v"], (int, float)) or not math.isfinite(p["v"]):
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
    """index.json lists every metric file on disk, in display order."""
    items = []
    for mid in METRIC_IDS:
        p = OUT_DIR / f"{mid}.json"
        if not p.exists():
            continue
        d = json.loads(p.read_text(encoding="utf-8"))
        items.append({"id": d["id"], "title": d["title"], "question": d["question"], "headline": d["headline"]})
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
        day = max(fetched[k] for k in required)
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
