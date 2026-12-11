"""Prediction tracker (web/pages_predictions.py + content/predictions/tracker.yaml)."""
import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("pages_predictions", ROOT / "web" / "pages_predictions.py")
PP = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(PP)

END = datetime(2026, 12, 11, 12, tzinfo=timezone.utc)


def story(i, title, summary="", cat="society", days_ago=1, tags=(), side="bad", importance=5):
    dt = END - timedelta(days=days_ago)
    return {"id": f"s{i}", "title": title, "summary_text": summary, "tags": list(tags), "category": cat,
            "dt": dt, "day": dt.strftime("%Y-%m-%d"), "side": side, "importance": importance, "url": f"/news/s{i}/"}


@pytest.mark.parametrize("raw,text,kind,v", [
    ("100", "100%", "exact", 100), (">40", "Over 40%", "over", 40), ("<5", "Under 5%", "under", 5),
    ("80%", "80%", "exact", 80), (" >95 ", "Over 95%", "over", 95),
])
def test_parse_conf(raw, text, kind, v):
    c = PP.parse_conf(raw)
    assert (c["text"], c["kind"], c["v"]) == (text, kind, v)


def test_parse_conf_text_and_range():
    assert PP.parse_conf(None, "Likely")["text"] == "Likely"
    assert PP.parse_conf(None) is None
    with pytest.raises(ValueError):
        PP.parse_conf("140")


def test_signals_require_scope_title_watch_and_hacker_news():
    stories = [
        story(1, "Goldman Sachs sees AI taking American jobs"),                      # title_watch hit
        story(2, "New model for developers", "great for developers and jobs"),     # 'jobs' only in summary
        story(3, "Bank hit by ransomware", cat="hacking"),                          # scoped + term
        story(4, "Bank posts record profit", cat="companies"),                      # out of scope
        story(5, "Show: my app", "Discussed on Hacker News", cat="products"),       # not a hack
    ]
    sig = PP.Signals(stories, END)
    jobs = {"title_watch": ["jobs"], "require": ["jobs", "workers"]}
    assert [s["id"] for s in sig.hits(jobs)] == ["s1"]
    bank = {"watch": ["bank"], "scope_cats": ["hacking", "security"]}
    assert [s["id"] for s in sig.hits(bank)] == ["s3"]
    assert sig.hits({"watch": ["hacker"]}) == []


def test_latest_prefers_headline_matches():
    stories = [story(1, "Big unrelated launch", "mentions layoffs once", importance=9),
               story(2, "Meta announces layoffs as AI costs mount", importance=3)]
    sig = PP.Signals(stories, END)
    s = sig.summarize(sig.hits({"watch": ["layoff"]}), latest_n=1)
    assert s["latest"][0]["id"] == "s2" and s["n30"] == 2 and len(s["bars"]) == 12


def test_load_tracker_rejects_unknown_leads_to(tmp_path):
    d = tmp_path / "content" / "predictions"
    d.mkdir(parents=True)
    (d / "tracker.yaml").write_text(yaml.safe_dump({"predictions": [
        {"id": "a", "title": "A", "claim": "x", "leads_to": ["nope"]}]}))
    with pytest.raises(ValueError):
        PP.load_tracker(tmp_path)


def test_real_tracker_prepares():
    tracker = PP.load_tracker(ROOT)
    assert tracker and tracker["thesis"]["headline"]
    ids = [p["id"] for p in tracker["predictions"]]
    assert ids == ["job-loss", "market-crash", "foreclosures", "housing-prices", "hacking", "pain", "superintelligence"]
    posts = [{"slug": "we-are-cooked", "title": "We're cooked", "tracks": ids, "dt": END}]
    stories = [story(1, "Tech layoffs hit 45,000 jobs"), story(2, "AI agents hack banks", cat="hacking"),
               story(3, "Nasdaq sell-off deepens", cat="companies")]
    proof_ids = [i for it in tracker["track_record"]["items"] for i in it["proof"]]
    stories += [dict(story(100 + n, f"Proof story {n}", cat="research", days_ago=400 + n), id=i)
                for n, i in enumerate(proof_ids)]
    data = PP.prepare(tracker, stories, posts, END)
    by = data["by_id"]
    assert by["job-loss"]["signal"]["n30"] >= 1 and by["hacking"]["signal"]["n30"] >= 1
    assert by["market-crash"]["signal"]["n30"] == 1
    assert all(p["articles"] == posts for p in data["preds"])
    assert [q["id"] for q in by["foreclosures"]["leads_to_items"]] == ["housing-prices"]
    assert {q["id"] for q in by["pain"]["fed_by"]} == {"market-crash", "housing-prices", "hacking"}
    # every confidence in the file parses, nested ones included
    for p in data["preds"]:
        for c in PP._flatten(p["calls"]):
            assert c["conf"] is None or c["conf"]["text"]
    assert [t["conf"]["text"] for t in by["superintelligence"]["takeoff"]["points"]] == ["Under 5%", "Over 25%", "Over 90%"]
    sc = data["scorecard"]
    assert sc["predictions"] == 7 and sc["calls"] > 30 and 0 < sc["now"] < sc["calls"]
    cz = data["cascade"]
    assert {n["id"] for n in cz["nodes"]} == {"ai", *ids}
    assert any(e["kind"] == "escape" for e in cz["edges"])


def test_track_record_resolves_proof_and_validates():
    tracker = PP.load_tracker(ROOT)
    proof_ids = [i for it in tracker["track_record"]["items"] for i in it["proof"]]
    stories = [dict(story(n, f"Proof {n}", days_ago=10 + n), id=i) for n, i in enumerate(proof_ids)]
    rec = PP.track_record(tracker, stories)
    assert len(rec["items"]) == len(tracker["track_record"]["items"]) >= 6
    first = rec["items"][0]
    assert first["verdict"] == "Came true" and first["proof"][0]["dt"] >= first["proof"][-1]["dt"]
    assert {it["next"] for it in rec["items"] if it.get("next")} <= {p["id"] for p in tracker["predictions"]}
    with pytest.raises(ValueError):
        PP.track_record(tracker, stories[1:])  # a proof story missing from the archive fails the build


def test_track_record_proof_ids_exist_in_archive():
    import json
    tracker = PP.load_tracker(ROOT)
    have = {json.loads(f.read_text())["id"] for f in (ROOT / "data" / "stories").glob("*/*/*.json")}
    missing = [i for it in tracker["track_record"]["items"] for i in it["proof"] if i not in have]
    assert not missing, missing
