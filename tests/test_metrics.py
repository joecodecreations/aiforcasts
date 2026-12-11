"""Tests for pipeline/metrics.py: trend math, parsing, the data/metrics file contract, failure handling.

Run: .venv/bin/python -m pytest -q tests/test_metrics.py   (no network needed)
"""
import csv
import io
import json
from datetime import date, timedelta

import pytest

from pipeline import metrics as M

KINDS = {"capability", "science", "compute", "policy", "safety", "legal"}


def series(start: str, months: int, every_days: int, f) -> list[dict]:
    d0 = date.fromisoformat(start)
    out = []
    for i in range(0, months * 30, every_days):
        d = d0 + timedelta(days=i)
        out.append({"d": d.isoformat(), "v": f(M.decimal_year(d.isoformat()) - M.decimal_year(start)),
                    "label": f"m{i}", "org": "", "frontier": True})
    return out


# ---------------------------------------------------------------- trend math

def test_doubling_every_six_months_is_4x_per_year():
    pts = series("2018-01-01", 72, 20, lambda t: 1e20 * 2 ** (t / 0.5))
    t = M.fit_loglinear(pts, "2018-01-01")
    assert t["per_year"] == pytest.approx(4.0, rel=1e-3)
    assert t["doubling_months"] == pytest.approx(6.0, abs=0.05)
    assert t["r2"] == pytest.approx(1.0)
    assert t["from"] == "2018-01-01"
    (d0, v0), (d1, v1) = t["line"]
    assert d0 == "2018-01-01" and v0 == pytest.approx(1e20, rel=1e-3)
    # the drawn line runs ~2 years past the last fitted point
    assert M.decimal_year(d1) - M.decimal_year(t["to"]) == pytest.approx(2.0, abs=0.01)


def test_falling_quantity_has_per_year_below_one_and_negative_doubling():
    pts = series("2023-01-01", 24, 15, lambda t: 40.0 * 0.5 ** (t / 0.25))  # halves every 3 months
    t = M.fit_loglinear(pts, "2023-01-01")
    assert t["per_year"] == pytest.approx(1 / 16, rel=1e-2)
    assert t["doubling_months"] == pytest.approx(-3.0, abs=0.05)


def test_fit_window_and_extend_from():
    pts = series("2010-01-01", 200, 30, lambda t: 10 ** (t / 2))
    t = M.fit_loglinear(pts, "2015-01-01", extend_from="2030-06-01")
    assert t["from"] == "2015-01-01"
    assert t["n"] == len([p for p in pts if p["d"] >= "2015-01-01"])
    assert t["line"][1][0][:4] == "2032"


def test_linear_fit_reports_units_per_year():
    pts = series("2024-09-12", 26, 20, lambda t: 130 + 14 * t)
    t = M.fit_linear(pts, "2024-09-12")
    assert t["per_year"] == pytest.approx(14.0, abs=0.01)
    assert t["doubling_months"] is None
    assert t["r2"] == pytest.approx(1.0)


def test_ols_needs_three_points():
    with pytest.raises(ValueError):
        M.ols([2020.0, 2021.0], [1.0, 2.0])


def test_eta_for_trend():
    pts = series("2020-01-01", 60, 30, lambda t: 1.0 * 2 ** t)  # doubles yearly from 1.0
    t = M.fit_loglinear(pts, "2020-01-01")
    assert M.eta_for(t, 8.0) == "2023-01"
    falling = M.fit_loglinear(series("2020-01-01", 60, 30, lambda t: 2 ** -t), "2020-01-01")
    assert M.eta_for(falling, 8.0) is None


def test_decimal_year_round_trip():
    for d in ("2016-02-29", "2024-12-31", "2025-07-01"):
        assert M.from_decimal_year(M.decimal_year(d)) == d


# ---------------------------------------------------------------- parsing helpers

@pytest.mark.parametrize("cell,want", [
    ("3.8e25", 3.8e25), ("15600000000000", 1.56e13), ("", None), (None, None), ("0", None),
    ("-5", None), ("n/a", None), ("nan", None),
    ("2167000000000,36000000000000", None),  # Epoch multi-value cell: ambiguous, never glued together
])
def test_num(cell, want):
    assert M.num(cell) == want


def test_parse_day():
    assert M.parse_day("2023-03-14") == "2023-03-14"
    assert M.parse_day("2026-12-03T16:41:52.000Z") == "2026-12-03"
    assert M.parse_day(date(2020, 5, 28)) == "2020-05-28"
    assert M.parse_day("2023-02-30") is None
    assert M.parse_day("") is None


def test_clean_org_drops_epoch_tags_and_duplicates():
    assert M.clean_org("Microsoft #confident") == "Microsoft"
    assert M.clean_org("Google DeepMind,Google DeepMind") == "Google DeepMind"
    assert M.clean_org("Microsoft,OpenAI") == "Microsoft, OpenAI"


def test_sig_and_formatters():
    assert M.sig(7.4245248e18) == 7.425e18
    assert M.fmt_sci(5.0000000001e26) == "5×10²⁶"
    assert M.fmt_sci(3.8e25) == "3.8×10²⁵"
    assert M.fmt_big(1_475_000) == "1.5 million"
    assert M.fmt_big(3e12) == "3 trillion"
    assert M.fmt_usd(387_800_000) == "$388 million"
    assert M.fmt_usd(0.1225) == "$0.12"
    assert M.fmt_factor(4.928) == "4.9×" and M.fmt_factor(41.7) == "42×"


def test_mark_records_and_record():
    pts = [{"d": "2020-01-01", "v": 5}, {"d": "2021-01-01", "v": 3}, {"d": "2022-01-01", "v": 9},
           {"d": "2023-01-01", "v": 9}]
    M.mark_records(pts)
    assert [p["frontier"] for p in pts] == [True, False, True, False]
    full = [dict(p, label=str(i), org="") for i, p in enumerate(pts)]
    assert M.record(full) == {"label": "2", "v": 9, "d": "2022-01-01"}
    assert M.record(full, lowest=True)["v"] == 3


def test_best_to_date_keeps_only_new_bests_as_percent():
    rows = [
        {"Model version": "a_high", "mean_score": "0.30", "Release date": "2024-01-01", "Organization": "X"},
        {"Model version": "b", "mean_score": "0.25", "Release date": "2024-02-01", "Organization": "Y"},
        {"Model version": "c-2025-01-31_low", "mean_score": "0.60", "Release date": "2025-01-31", "Organization": "Z"},
        {"Model version": "d", "mean_score": "", "Release date": "2025-03-01", "Organization": "Z"},
    ]
    pts = M.best_to_date(rows, {"a_high": "Model A"})
    assert [(p["label"], p["v"]) for p in pts] == [("Model A", 30.0), ("c (low)", 60.0)]
    assert all(p["frontier"] for p in pts)


def _csv(rows: list[dict]) -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=list(rows[0]))
    w.writeheader()
    w.writerows(rows)
    return buf.getvalue()


def test_training_compute_builder_on_synthetic_csv(tmp_path):
    rows = []
    for i, year in enumerate(range(2018, 2026)):
        rows.append({"Model": f"Frontier {year}", "Organization": "Lab", "Publication date": f"{year}-06-01",
                     "Training compute (FLOP)": f"{1e21 * 4 ** i:.6g}", "Parameters": "", "Domain": "Language",
                     "Training dataset size (total)": "", "Training compute cost (2023 USD)": "",
                     "Frontier model": "True", "Confidence": "Likely", "Base model": ""})
    rows.append(dict(rows[0], Model="Small", **{"Frontier model": "", "Training compute (FLOP)": "1e18"}))
    notable = tmp_path / "notable.csv"
    notable.write_text(_csv(rows), encoding="utf-8")
    doc = M.finalize(M.build_training_compute({"paths": {"epoch_notable": notable}, "fetched": "2026-12-11"}),
                     "2026-12-11")
    assert doc["trend"]["per_year"] == pytest.approx(4.0, rel=1e-3)
    assert doc["headline"]["value"] == "4.0×"
    assert doc["headline"]["latest"]["label"] == "Frontier 2025"
    assert sum(p["frontier"] for p in doc["points"]) == 8 and len(doc["points"]) == 9
    assert "_a" not in doc["trend"] and "n" not in doc["trend"]


# ---------------------------------------------------------------- writing / failure handling

def _doc(fetched="2026-12-11", v=1.0):
    return M.finalize({
        "id": "test-metric", "title": "T", "question": "Q?", "answer": "A.", "unit": "u", "axis_label": "u",
        "scale": "log", "format": "sci", "source": M.src_metr(fetched),
        "points": [{"d": "2020-01-01", "v": v, "label": "x", "org": "", "frontier": True}],
        "series": [], "trend": None, "milestones": [],
        "headline": {"value": "1", "text": "t", "latest": {"label": "x", "v": v, "d": "2020-01-01"}}, "notes": "",
    }, fetched)


def test_write_metric_skips_fetched_only_changes(tmp_path, monkeypatch):
    monkeypatch.setattr(M, "OUT_DIR", tmp_path)
    assert M.write_metric(_doc("2026-12-11")) == "written"
    first = (tmp_path / "test-metric.json").read_text(encoding="utf-8")
    assert M.write_metric(_doc("2026-12-18")) == "unchanged"
    assert (tmp_path / "test-metric.json").read_text(encoding="utf-8") == first
    assert M.write_metric(_doc("2026-12-18", v=2.0)) == "written"
    assert json.loads((tmp_path / "test-metric.json").read_text())["fetched"] == "2026-12-18"


def test_validate_rejects_empty_and_bad_values():
    d = _doc()
    with pytest.raises(ValueError):
        M.validate(dict(d, points=[]))
    with pytest.raises(ValueError):
        M.validate(dict(d, points=[{"d": "2020-01-01", "v": 0.0, "label": "", "org": "", "frontier": False}]))
    with pytest.raises(ValueError):
        M.validate(dict(d, scale="cubic"))


def test_finalize_sets_group_and_validate_checks_it():
    assert _doc()["group"] == "general" and list(_doc()) == M.CONTRACT_KEYS
    with pytest.raises(ValueError):
        M.validate(dict(_doc(), group="sports"))


@pytest.mark.parametrize("d,ok", [("2024-03-05", True), ("2024-03", True), ("2024-13", False), ("2024-3", False),
                                  ("2024-02-30", False), ("2024", False), ("", False)])
def test_point_day_accepts_days_and_months(d, ok):
    assert (M.point_day(d) == d) is ok


def test_validate_accepts_monthly_points():
    M.validate(dict(_doc(), points=[{"d": "2024-03", "v": 4, "label": "x", "org": "", "frontier": False}]))
    with pytest.raises(ValueError):
        M.validate(dict(_doc(), points=[{"d": "2024-3", "v": 4, "label": "x", "org": "", "frontier": False}]))


def test_curated_metric_builds_without_downloads(tmp_path, monkeypatch):
    out, raw = tmp_path / "metrics", tmp_path / "raw"
    out.mkdir()
    raw.mkdir()
    monkeypatch.setattr(M, "OUT_DIR", out)
    monkeypatch.setattr(M, "RAW_DIR", raw)
    status = M.run(["legal-bench", "legal-bar-exam", "legal-hallucination"], offline=True)
    assert set(status.values()) == {"written"}
    doc = json.loads((out / "legal-bar-exam.json").read_text(encoding="utf-8"))
    assert doc["fetched"] == M.LEGAL_VERIFIED and doc["group"] == "legal"
    idx = json.loads((out / "index.json").read_text(encoding="utf-8"))
    assert [i["id"] for i in idx] == ["legal-bench", "legal-bar-exam", "legal-hallucination"]


def test_missing_source_keeps_last_file(tmp_path, monkeypatch):
    out, raw = tmp_path / "metrics", tmp_path / "raw"
    out.mkdir()
    raw.mkdir()
    monkeypatch.setattr(M, "OUT_DIR", out)
    monkeypatch.setattr(M, "RAW_DIR", raw)
    keep = out / "training-compute.json"
    keep.write_text('{"id": "training-compute", "title": "t", "question": "q", "headline": {}}\n', encoding="utf-8")
    before = keep.read_text(encoding="utf-8")
    status = M.run(["training-compute"], offline=True)  # no cached raw files -> source unavailable
    assert status["training-compute"].startswith("failed")
    assert keep.read_text(encoding="utf-8") == before
    assert json.loads((out / "index.json").read_text())[0]["id"] == "training-compute"


# ---------------------------------------------------------------- legal metrics

def test_legalbench_table_matches_paper_shape():
    assert len(M.LEGALBENCH_2023) == 20 and len({r[0] for r in M.LEGALBENCH_2023}) == 20
    for row in M.LEGALBENCH_2023:
        assert len(row) == 2 + len(M.LEGALBENCH_CATEGORIES)
        assert all(0 <= v <= 100 for v in row[2:])
    doc = M.finalize(M.build_legal_bench({"paths": {}, "fetched": "2026-12-11"}), "2026-12-11")
    top = doc["points"][0]
    assert top["label"] == "GPT-4" and top["v"] == pytest.approx((82.9 + 59.2 + 89.9 + 75.2 + 79.4) / 5, abs=0.05)
    assert "all five" in doc["answer"] and doc["headline"]["latest"]["label"] == "GPT-4"


def test_bar_exam_points_and_human_baseline():
    doc = M.finalize(M.build_legal_bar_exam({"paths": {}, "fetched": "2026-12-11"}), "2026-12-11")
    by = {p["label"]: p for p in doc["points"]}
    assert by["GPT-4"]["v"] == 75.7 and by["GPT-4"]["frontier"] and not by["Claude 1.3"]["frontier"]
    assert [p["d"] for p in doc["points"]] == sorted(p["d"] for p in doc["points"])
    ms = doc["milestones"][0]
    assert ms["v"] == M.MBE_HUMAN_AVERAGE == 68.0 and ms["eta"] == "2023-03"
    assert doc["source"]["license"] == M.CITED[0]


def test_hallucination_rates_split_by_study():
    doc = M.finalize(M.build_legal_hallucination({"paths": {}, "fetched": "2026-12-11"}), "2026-12-11")
    assert doc["headline"]["value"] == "17–33%" and doc["headline"]["latest"]["label"] == "Lexis+ AI"
    assert all(0 < p["v"] < 100 for p in doc["points"]) and len(doc["points"]) == len(M.HALLUCINATION_RATES)
    assert "58% (GPT-4 Turbo) to 88% (Llama 2 13B Chat)" in doc["answer"]


def _cases_csv(rows):
    head = ["case_id", "Case Name", "Court", "State(s)", "Date", "Party(ies)", "AI Tool", "Hallucination Items"]
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=head)
    w.writeheader()
    for i, (d, party, state) in enumerate(rows):
        w.writerow({"case_id": i, "Case Name": f"Case {i}", "Court": "C", "State(s)": state, "Date": d,
                    "Party(ies)": party, "AI Tool": "", "Hallucination Items": "Fabricated: Case Law | x, y"})
    return buf.getvalue()


def test_hallucination_cases_counts_by_month(tmp_path):
    rows = []
    for i, month in enumerate(["2023-04", "2023-06"] + [f"{y}-{m:02d}" for y in (2024, 2025) for m in range(1, 13)]):
        n = 1 if month < "2024" else 2 ** (((int(month[:4]) - 2024) * 12 + int(month[5:]) - 1) // 3) + 1
        rows += [(f"{month}-1{k % 9}", "Lawyer" if k % 2 else "Pro Se Litigant", "USA" if k % 3 else "UK")
                 for k in range(n)]
    rows += [("2026-12-02", "Lawyer", "USA")] * 5          # running month: counted in the total, not plotted
    rows += [("", "Lawyer", "USA")]                         # undated row: ignored
    path = tmp_path / "cases.csv"
    path.write_text(_cases_csv(rows), encoding="utf-8")
    doc = M.finalize(M.build_legal_hallucination_cases({"paths": {"charlotin_cases": path},
                                                        "fetched": "2026-12-11"}), "2026-12-11")
    months = [p["d"] for p in doc["points"]]
    assert months[0] == "2023-04" and months[-1] == "2025-12" and "2023-05" not in months
    assert all(M.point_day(m) == m and len(m) == 7 for m in months)
    assert sum(p["v"] for p in doc["points"]) == len(rows) - 6
    assert doc["headline"]["value"] == f"{len(rows) - 1:,}"
    assert "May 2023" in doc["notes"]                       # empty months are named
    assert (doc["trend"]["from"], doc["trend"]["to"]) == ("2024-01", "2025-12")
    assert doc["trend"]["line"][1][0] == "2025-12-15" and doc["trend"]["per_year"] > 1
    assert doc["source"]["license"] == "CC BY 4.0" and doc["group"] == "legal"


def test_hallucination_cases_refuses_tiny_files(tmp_path):
    path = tmp_path / "cases.csv"
    path.write_text(_cases_csv([("2024-01-05", "Lawyer", "USA")] * 5), encoding="utf-8")
    with pytest.raises(M.SourceError):
        M.build_legal_hallucination_cases({"paths": {"charlotin_cases": path}, "fetched": "2026-12-11"})


# ---------------------------------------------------------------- committed data files (contract)

def _metric_files():
    return [M.OUT_DIR / f"{mid}.json" for mid in M.METRIC_IDS]


@pytest.mark.parametrize("path", _metric_files(), ids=M.METRIC_IDS)
def test_committed_metric_matches_contract(path):
    assert path.exists(), f"{path.name} missing: run python -m pipeline.metrics"
    assert path.stat().st_size < M.MAX_BYTES
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert list(doc) == M.CONTRACT_KEYS
    M.validate(doc)
    assert doc["id"] == path.stem
    assert set(doc["source"]) == {"name", "dataset", "url", "license", "license_url", "citation"}
    assert doc["group"] == M.group_of(doc["id"]) and doc["group"] in M.GROUPS
    if doc["group"] == "general":
        assert doc["source"]["license"] == "CC BY 4.0"
    else:   # legal: CC BY data, or CC BY papers plus figures quoted from a vendor announcement, always cited
        assert doc["source"]["license"] in ("CC BY 4.0", M.CITED[0])
        assert doc["source"]["citation"].strip() and doc["source"]["url"].startswith("https://")
    assert doc["source"]["license_url"].startswith("https://creativecommons.org/")
    assert M.parse_day(doc["fetched"]) == doc["fetched"]
    pts = doc["points"] or [p for s in doc["series"] for p in s["points"]]
    assert pts, "no points"
    for p in pts:
        assert set(p) - {"study"} == {"d", "v", "label", "org", "frontier"}  # study: optional group label
        assert M.point_day(p["d"]) == p["d"]
    if doc["series"]:
        assert doc["points"] == []
        for s in doc["series"]:
            assert set(s) == {"key", "name", "points"} and s["points"]
    if doc["trend"]:
        t = doc["trend"]
        assert set(t) == {"method", "from", "to", "per_year", "doubling_months", "r2", "line"}
        assert len(t["line"]) == 2 and t["line"][0][0] < t["line"][1][0]
        assert 0 <= t["r2"] <= 1
    for m in doc["milestones"]:
        assert set(m) == {"label", "v", "eta", "note"} and len(m["eta"]) == 7
    h = doc["headline"]
    assert h["value"] and h["text"] and set(h["latest"]) == {"label", "v", "d"}
    assert doc["answer"].strip() and "{" not in doc["answer"]


def test_index_lists_metrics_in_display_order():
    idx = json.loads((M.OUT_DIR / "index.json").read_text(encoding="utf-8"))
    assert [i["id"] for i in idx] == [m for m in M.METRIC_IDS if (M.OUT_DIR / f"{m}.json").exists()]
    groups = [i["group"] for i in idx]
    assert groups == sorted(groups, key=M.GROUPS.index), "general metrics first, then the legal group"
    assert "legal" in groups and "general" in groups
    for i in idx:
        assert set(i) == {"id", "group", "title", "question", "headline"}
        doc = json.loads((M.OUT_DIR / f"{i['id']}.json").read_text(encoding="utf-8"))
        assert i["headline"] == doc["headline"]


def test_metr_trend_matches_metr_published_doubling_time():
    doc = json.loads((M.OUT_DIR / "metr-time-horizon.json").read_text(encoding="utf-8"))
    # METR's own estimate (from 2023 on, excluding >16 h): 128.7 days = 4.2 months
    assert doc["trend"]["doubling_months"] == pytest.approx(128.744 / 30.44, abs=0.4)
    assert [m["v"] for m in doc["milestones"]] == [8, 40, 167, 2000]


def test_milestones_file():
    items = json.loads((M.OUT_DIR / "milestones.json").read_text(encoding="utf-8"))
    assert isinstance(items, list) and 25 <= len(items) <= 50
    assert 3 <= sum(i["kind"] == "legal" for i in items) <= 6
    days = [i["d"] for i in items]
    assert days == sorted(days)
    for i in items:
        assert set(i) == {"d", "title", "what", "kind", "url"}
        assert M.parse_day(i["d"]) == i["d"] and "2012-01-01" <= i["d"]
        assert i["kind"] in KINDS
        assert i["url"].startswith("https://")
        assert i["title"].strip() and i["what"].strip().endswith(".")
    assert len({i["url"] for i in items}) == len(items)


def test_every_metric_file_is_registered():
    on_disk = {p.stem for p in M.OUT_DIR.glob("*.json")} - {"index", "milestones"}
    assert on_disk == set(M.METRIC_IDS)
    assert [m for m in M.METRIC_IDS if m.startswith("legal-")] == M.METRIC_IDS[-4:]


def test_no_empty_files_in_metrics_dir():
    for p in M.OUT_DIR.glob("*.json"):
        text = p.read_text(encoding="utf-8").strip()
        assert text and json.loads(text), f"{p.name} is empty"


def test_offline_rebuild_is_deterministic():
    """With cached raw files, building twice gives identical documents (skipped on a fresh checkout)."""
    paths = {k: M.RAW_DIR / s["file"] for k, s in M.SOURCES.items()}
    if not all(p.exists() for p in paths.values()):
        pytest.skip("no cached raw downloads")
    for mid, builder, req, opt in M.METRICS:
        ctx = {"paths": paths, "fetched": "2026-12-11"}
        a = M.dumps(M.finalize(builder(ctx), "2026-12-11"))
        b = M.dumps(M.finalize(builder(ctx), "2026-12-11"))
        assert a == b, mid
