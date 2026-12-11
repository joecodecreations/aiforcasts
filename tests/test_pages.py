"""Chart pages (/data/, /superintelligence/): number formatting, growth wording, buckets,
superintelligence story matching and metric-file loading. No network, no site build."""
from __future__ import annotations

import importlib.util
import json
import sys
from datetime import date
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parents[1] / "web"
sys.path.insert(0, str(WEB))


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, WEB / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


pd = _load("pages_data")
si = _load("pages_si")


# --------------------------------------------------------------------------- formatting

@pytest.mark.parametrize("fmt,v,want", [
    ("pct", 95.1, "95.1%"),
    ("pct", 40.0, "40%"),
    ("usd", 37.5, "$37.5"),
    ("usd", 0.1225, "$0.12"),
    ("hours", 17.4, "17.4 h"),
    ("hours", 0.5, "30 min"),
    ("hours", 2 / 3600, "2 s"),
    ("int", 1234, "1,234"),
    ("float", 173, "173"),
])
def test_fmt_num(fmt, v, want):
    assert pd.fmt_num(fmt, v) == want


def test_fmt_num_bad_values():
    assert pd.fmt_num("sci", None) == "–"
    assert pd.fmt_num("sci", float("nan")) == "–"
    assert pd.fmt_num("sci", "n/a") == "n/a"


def test_sci_uses_superscripts():
    out = pd.fmt_num("sci", 9.4e26)
    assert out.startswith("9.4×10") and "²⁶" in out


# --------------------------------------------------------------------------- growth wording

def _metric(**kw) -> dict:
    m = {"id": "x", "scale": "log", "format": "sci", "unit": "FLOP", "points": [], "series": [],
         "trend": {"method": "log-linear OLS", "per_year": 4.9, "doubling_months": 5.2, "r2": 0.94,
                   "from": "2018-01-01", "to": "2026-09-03"}}
    m.update(kw)
    return m


def test_growth_rising_log_metric():
    g = si.growth(_metric())
    assert g["rate"] == "×4.9 per year"
    assert g["double"] == "doubles every 5.2 months"
    assert "R² = 0.94" in g["sentence"] and "extrapolat" not in g["sentence"]


def test_growth_falling_price_reads_cheaper_and_halves():
    g = si.growth(_metric(id="inference-price", format="usd", unit="USD per 1M tokens",
                          trend={"method": "log-linear OLS", "per_year": 0.0237, "doubling_months": -2.2, "r2": 0.76}))
    assert g["rate"] == "42× cheaper per year"
    assert g["double"] == "halves every 2.2 months"
    assert "doubles" not in g["sentence"]


def test_growth_linear_index_has_no_doubling():
    g = si.growth(_metric(id="capabilities-index", scale="linear", format="float", unit="ECI",
                          trend={"method": "linear OLS", "per_year": 16.4, "doubling_months": None, "r2": 0.99}))
    assert g["rate"].startswith("+16.4") and g["rate"].endswith("per year")
    assert g["double"] is None


def test_growth_without_trend_is_empty():
    g = si.growth(_metric(trend=None))
    assert g["rate"] is None and g["double"] is None and g["sentence"] == ""


# --------------------------------------------------------------------------- buckets

def _rows(start: date, n: int):
    from datetime import timedelta
    return [(start + timedelta(days=i), 2, 1, 10) for i in range(n)]


def test_week_buckets_flag_partial_edges():
    rows = _rows(date(2026, 12, 2), 15)               # Wed Dec 2 .. Wed Dec 16: part, full (Dec 7-13), part
    out = pd.buckets(rows, date(2026, 12, 2), date(2026, 12, 16), "week")
    assert [b["partial"] for b in out] == [True, False, True]
    assert [b["start"] for b in out] == ["2026-12-02", "2026-12-07", "2026-12-14"]
    assert sum(b["good"] for b in out) == 30 and sum(b["bad"] for b in out) == 15
    assert out[1]["label"].startswith("Week of")


def test_day_buckets_never_partial():
    rows = _rows(date(2026, 12, 1), 3)
    out = pd.buckets(rows, date(2026, 12, 1), date(2026, 12, 3), "day")
    assert len(out) == 3 and not any(b["partial"] for b in out)
    assert out[0]["good_pct"] == pytest.approx(66.7)


# --------------------------------------------------------------------------- superintelligence matching

@pytest.mark.parametrize("story,want", [
    ({"title": "Lab says AGI is five years away"}, True),
    ({"title": "Researchers study recursive self-improvement"}, True),
    ({"title": "New alignment research team formed"}, True),
    ({"title": "ASI timelines debated"}, True),
    ({"title": "Chip exports tighten", "tags": ["superintelligence"]}, True),
    ({"title": "Basic income pilot launches in the city"}, False),   # 'asi' inside a word is not ASI
    ({"title": "Startup raises seed round", "summary_text": "Raised money for a CRM."}, False),
])
def test_si_match(story, want):
    assert si.si_match(story) is want


# --------------------------------------------------------------------------- metric files

def test_load_metrics_missing_dir(tmp_path):
    assert si.load_metrics(tmp_path / "nope") == ([], [], [])


def test_load_metrics_partial_and_bad_files(tmp_path):
    (tmp_path / "index.json").write_text(json.dumps([{"id": "b"}, {"id": "a", "title": "From index"}]))
    (tmp_path / "a.json").write_text(json.dumps({"id": "a", "scale": "log", "points": [
        {"d": "2024-01-01", "v": 10}, {"d": "2023-01-01", "v": 0}, {"d": "2025-01-01", "v": "bad"}]}))
    (tmp_path / "b.json").write_text(json.dumps({"id": "b", "points": [{"d": "2025", "v": 1}]}))
    (tmp_path / "empty.json").write_text(json.dumps({"id": "empty", "points": []}))
    (tmp_path / "broken.json").write_text("{not json")
    (tmp_path / "milestones.json").write_text(json.dumps([
        {"d": "2025-07-21", "title": "Later"}, {"d": "2024-10-08", "title": "Earlier"}, {"title": "no date"}]))
    metrics, milestones, publish = si.load_metrics(tmp_path)
    assert [m["id"] for m in metrics] == ["b", "a"]                     # index order, empty/broken skipped
    assert metrics[1]["title"] == "From index"
    assert [p["v"] for p in metrics[1]["points"]] == [10.0]             # zero dropped on log scale, bad value dropped
    assert [m["title"] for m in milestones] == ["Earlier", "Later"]
    assert {p.name for p in publish} == {"index.json", "milestones.json", "a.json", "b.json"}


def test_real_metric_files_load_if_present():
    mdir = WEB.parent / "data" / "metrics"
    if not mdir.is_dir():
        pytest.skip("no data/metrics yet")
    metrics, milestones, _ = si.load_metrics(mdir)
    assert metrics, "metric files exist but none loaded"
    for m in metrics:
        src = m.get("source") or {}
        assert src.get("license") and src.get("citation"), f"{m['id']} is missing license or citation"
        g = si.growth(m)
        if (m.get("trend") or {}).get("per_year") is not None:
            assert g["rate"], m["id"]


# --------------------------------------------------------------------------- /benchmarks/

bm = _load("pages_benchmarks")


def _bench_metric() -> dict:
    return {"id": "benchmarks", "format": "pct", "scale": "linear", "points": [], "series": [
        {"key": "gpqa-diamond", "name": "GPQA Diamond (PhD-level science)", "points": [
            {"d": "2025-01-10", "v": 80.0, "label": "A"}, {"d": "2026-03-01", "v": 92.0, "label": "B"},
            {"d": "2026-06-01", "v": 92.0, "label": "C"}]},
        {"key": "swe-bench-verified", "name": "SWE-bench Verified (real software bugs)", "points": [
            {"d": "2026-05-01", "v": 40.0, "label": "D"}]},
        {"key": "math-level-5", "name": "MATH Level 5 (competition math)", "points": [
            {"d": "2024-01-01", "v": 98.0, "label": "E"}]},
    ]}


def test_bench_rows_status_change_and_ties():
    rows = si.bench_rows(_bench_metric(), date(2026, 12, 11))
    gp, swe, mth = rows
    assert (gp["value"], gp["label"], gp["status"]) == ("92%", "C", "Nearly solved")   # a tie goes to the newer record
    assert gp["change"] == 12.0 and gp["change_t"].startswith("+12")
    assert swe["status"] == "Mostly unsolved" and swe["change"] is None and swe["change_t"].startswith("First tracked")
    assert mth["change"] == 0.0 and mth["change_t"] == "No new record in 12 months"
    assert (gp["short"], gp["what"]) == ("GPQA Diamond", "PhD-level science")
    s = si.bench_summary(rows)
    assert (s["n"], s["solved"], s["newest"]["label"], s["lowest"]["short"]) == (3, 2, "C", "SWE-bench Verified")


def test_bench_rows_without_file():
    assert si.bench_rows(None, date(2026, 12, 11)) == [] and si.bench_summary([]) is None


@pytest.mark.parametrize("title,want", [
    ("New model tops SWE-bench Verified", True),
    ("Lab posts record on Humanity's Last Exam", True),
    ("METR measures a longer time horizon", True),
    ("AI passes the bar exam", True),
    ("Company releases benchmarking suite", True),
    ("New metric for data centers", False),          # 'metr' inside a word
    ("Startup names its model Aimee", False),        # 'aime' inside a word, wrong case
])
def test_benchmark_news_match(title, want):
    assert bm.news_match({"title": title}) is want


def test_glossary_matches_each_series_once():
    names = [bm._gloss(k, n)[0] for k, n in [("gpqa-diamond", "GPQA Diamond"), ("math-level-5", "MATH Level 5 (competition math)"),
                                             ("otis-mock-aime", "OTIS Mock AIME 2024–2025 (olympiad qualifier math)"),
                                             ("swe-bench-verified", "SWE-bench Verified"), ("frontiermath", "FrontierMath Tiers 1–3"),
                                             ("frontiermath-tier-4", "FrontierMath Tier 4 (hardest research math)"),
                                             ("capabilities-index", "Epoch Capabilities Index"), ("metr-time-horizon", "Length of tasks")]]
    assert len(set(names)) == len(names)
    assert bm._gloss("legal-court-hallucinations", "Court filings with AI-hallucinated citations")[0].startswith("AI-hallucinated")


def test_legal_files_are_kept_off_superintelligence():
    assert si.is_legal({"id": "legal-bar-exam"}) and si.is_legal({"id": "x", "_file": "legal-x.json"})
    assert not si.is_legal({"id": "benchmarks", "_file": "benchmarks.json"})
