#!/usr/bin/env python3
"""Tell IndexNow (Bing and partners) about pages that changed in recent commits.

    python tools/indexnow.py --since-commits 1     # stories added by the last commit
    python tools/indexnow.py --urls https://aiforcasts.com/ ...
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from pipeline.common import site_config, story_url  # noqa: E402


def changed_story_urls(n: int) -> list[str]:
    out = subprocess.run(
        ["git", "diff", "--name-only", "--diff-filter=AM", f"HEAD~{n}", "HEAD", "--", "data/stories", "data/digests"],
        cwd=ROOT, capture_output=True, text=True, check=False).stdout.split()
    paths, days = [], set()
    for rel in out:
        p = ROOT / rel
        if not p.exists() or p.suffix != ".json":
            continue
        if rel.startswith("data/stories/"):
            s = json.loads(p.read_text(encoding="utf-8"))
            paths.append(story_url(s))
            days.add(s["date"][:10])
        elif rel.startswith("data/digests/days/"):
            days.add(p.stem)
    for d in sorted(days):
        paths.append(f"/archive/{d[:4]}/{d[5:7]}/{d[8:]}/")
    return paths


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--since-commits", type=int, default=1)
    ap.add_argument("--urls", nargs="*")
    a = ap.parse_args()
    site = site_config()
    base = site["url"].rstrip("/")
    key = site.get("indexnow_key")
    if not key:
        print("no indexnow_key in config/site.yaml")
        return 0
    urls = a.urls or [base + p for p in changed_story_urls(a.since_commits)]
    if not urls:
        print("nothing to submit")
        return 0
    urls = sorted(set(urls + [base + "/"]))[:10000]
    body = json.dumps({"host": base.split("://", 1)[1], "key": key, "keyLocation": f"{base}/{key}.txt",
                       "urlList": urls}).encode()
    req = urllib.request.Request("https://api.indexnow.org/indexnow", data=body,
                                 headers={"Content-Type": "application/json; charset=utf-8"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            print(f"IndexNow HTTP {r.status}: {len(urls)} URLs")
    except urllib.error.HTTPError as e:
        print(f"IndexNow HTTP {e.code}: {e.read()[:200]!r}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
