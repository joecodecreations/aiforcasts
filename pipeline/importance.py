"""Deterministic importance score, 0-100. Recency is NOT included (that's a view concern).

  HN points      up to 45   45 * log10(1+points) / log10(1+1500)      (1500+ points = max)
  HN comments    up to 10   10 * log10(1+comments) / log10(1+800)
  coverage       up to 24   8 per extra distinct source domain
  feed weight    up to 20   4 * highest weight (1-5) among the feeds that carried it
  official       12         any source on an official lab/company domain or an official feed

Typical values: official lab post alone 32; single major-desk article 16; HN-only 120 points ~33,
HN 500 points ~46; official post that also hit HN with 800 points and press pickup ~85-100.
"""
from __future__ import annotations

import math

from . import domains

HN_MAX, HN_CAP = 45.0, 1500
COMMENTS_MAX, COMMENTS_CAP = 10.0, 800
PER_EXTRA_SOURCE, COVERAGE_MAX = 8, 24
WEIGHT_MULT = 4
OFFICIAL_BONUS = 12


def _log_share(x: float, cap: float) -> float:
    if not x or x <= 0:
        return 0.0
    return min(1.0, math.log10(1 + x) / math.log10(1 + cap))


def score(story: dict, feeds: dict[str, dict] | None = None) -> int:
    sig = story.get("signals") or {}
    sources = story.get("sources") or []
    feeds = feeds or {}
    s = HN_MAX * _log_share(sig.get("hn_points") or 0, HN_CAP)
    s += COMMENTS_MAX * _log_share(sig.get("hn_comments") or 0, COMMENTS_CAP)
    n_domains = len({domains.host_path(src.get("url", ""))[0] for src in sources if src.get("url")})
    s += min(COVERAGE_MAX, PER_EXTRA_SOURCE * max(0, n_domains - 1))
    fids = sig.get("feed_ids") or []
    weights = [int(feeds[f].get("weight", 3)) for f in fids if f in feeds]
    if "anthropic" in fids and "anthropic" not in feeds:
        weights.append(5)
    s += WEIGHT_MULT * (max(weights) if weights else 0)
    official = any(domains.is_official(src.get("url", "")) for src in sources) \
        or any(feeds.get(f, {}).get("official") for f in fids) or "anthropic" in fids
    if official:
        s += OFFICIAL_BONUS
    return int(round(max(0.0, min(100.0, s))))
