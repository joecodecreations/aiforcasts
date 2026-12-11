"""One-off migration (2026-12-11): move existing stories into the new `legal` category.

Stories the AI hasn't touched are handled by `python -m pipeline.classify --reclassify`. Stories the AI
categorized picked from a list that had no `legal`, so for those we move only when the deterministic
classifier now says `legal` AND legal keywords also appear in the AI's own summary (two independent signals).

  python tools/move_to_legal.py [--dry-run]
"""
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from pipeline import classify  # noqa: E402
from pipeline.common import STORY_KEYS, load_stories  # noqa: E402
from pipeline.feeds import feeds_by_id  # noqa: E402

dry = "--dry-run" in sys.argv
fmap = feeds_by_id()
moves, examples = Counter(), []
for s in load_stories():
    if not s.get("ai") or s.get("category") == "legal":
        continue
    cat, _tags = classify.classify_story(s, fmap)
    if cat != "legal":
        continue
    sc = classify.scores(s.get("summary") or "", " ".join(s.get("key_points") or []))
    if sc.get("legal", 0) < classify.QUALIFY:
        continue
    moves[s["category"]] += 1
    examples.append(f"{s['category']:>12} -> legal | {s['title'][:95]}")
    if not dry:
        path = ROOT / s["_path"] if not Path(s["_path"]).is_absolute() else Path(s["_path"])
        cur = json.loads(path.read_text(encoding="utf-8"))
        if cur.get("id") == s["id"]:
            cur["category"] = "legal"
            path.write_text(json.dumps({k: cur.get(k) for k in STORY_KEYS}, ensure_ascii=False, indent=2) + "\n",
                            encoding="utf-8")
print("\n".join(examples[:40]))
print(json.dumps({"moved": sum(moves.values()), "from": dict(moves), "dry_run": dry}))
