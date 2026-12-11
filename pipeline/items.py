"""Candidate items: the normalized shape every source (feeds, HN, scrapers) produces.

A candidate is a plain dict:
  url, title, publisher, date (datetime UTC), origin ("hn"|"rss"|"agent"),
  feed_id, weight (0-5), ai_only, official, category_hint,
  hn_id, hn_points, hn_comments, description, image (feed-provided {url, alt, credit} or None)
"""
from __future__ import annotations

import html
import re
from datetime import datetime, timezone

from . import domains

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_SEP_RE = re.compile(r"\s+(\||–|—|-|·|::|»)\s+")
_HN_SUFFIX = re.compile(r"\s*[\[(](?:pdf|video|audio|slides|paywalled|paywall)[\])]\s*$", re.I)


def strip_html(text: str) -> str:
    text = html.unescape(_TAG_RE.sub(" ", text or ""))
    text = html.unescape(text)  # double-encoded feeds (&amp;#8217;)
    return _WS_RE.sub(" ", text).strip()


def clean_description(text: str, limit: int = 400) -> str:
    text = strip_html(text)
    # Drop RSS boilerplate tails like "The post X appeared first on Y." / "Continue reading..."
    text = re.sub(r"\s*(The post .{0,200} appeared first on .{0,80}\.?|Continue reading.*|Read more.*|\[(?:…|\.\.\.)\])\s*$",
                  "", text, flags=re.I)
    if len(text) > limit:
        cut = text[:limit - 1].rsplit(" ", 1)[0].rstrip(",;:-–— ")
        text = cut + "…"
    return text


def _norm_name(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def clean_title(title: str, publisher: str = "", url: str = "") -> str:
    """Strip site-name suffixes (" | Publisher", " - The Verge"), HN [pdf]/[video] markers, entities."""
    t = strip_html(title)
    t = _HN_SUFFIX.sub("", t)
    names = {_norm_name(publisher), _norm_name(domains.publisher_for(url)) if url else ""}
    host = domains.host_path(url)[0] if url else ""
    if host:
        names.add(_norm_name(host.split(".")[-2] if host.count(".") >= 1 else host))
        names.add(_norm_name(host))
    names.discard("")
    for _ in range(2):
        found = list(_SEP_RE.finditer(t))
        if not found:
            break
        m = found[-1]
        head, sep, tail = t[:m.start()].strip(), m.group(1), t[m.end():].strip()
        tail_n = _norm_name(tail)
        is_site = bool(tail_n) and any(n and (tail_n == n or tail_n.startswith(n) or n.startswith(tail_n)) for n in names)
        # " | Anything short" is nearly always a site name; " - X" only when X is a known site name.
        if (sep in ("|", "::", "»") and len(tail.split()) <= 5) or is_site:
            if len(head) >= 12:
                t = head
                continue
        break
    return t.strip(" -|–—")


def parse_dt(value) -> datetime | None:
    """Parse ISO / RFC 2822 / struct_time / epoch into an aware UTC datetime."""
    if value is None or value == "":
        return None
    try:
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(value, timezone.utc)
        if hasattr(value, "tm_year"):
            import calendar
            return datetime.fromtimestamp(calendar.timegm(value), timezone.utc)
        if isinstance(value, datetime):
            dt = value
        else:
            s = str(value).strip()
            try:
                dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
            except ValueError:
                from dateutil import parser as dparser
                dt = dparser.parse(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        dt = dt.astimezone(timezone.utc).replace(microsecond=0)
        if dt.year < 1995 or dt.year > 2100:
            return None
        return dt
    except (ValueError, OverflowError, TypeError):
        return None


def make_candidate(**kw) -> dict:
    c = {
        "url": "", "title": "", "publisher": "", "date": None, "origin": "rss",
        "feed_id": None, "weight": 0, "ai_only": False, "official": False, "category_hint": None,
        "hn_id": None, "hn_points": None, "hn_comments": None, "description": "", "image": None,
    }
    c.update(kw)
    if not c["publisher"] and c["url"]:
        c["publisher"] = domains.publisher_for(c["url"])
    c["title"] = clean_title(c["title"], c["publisher"], c["url"])
    c["description"] = clean_description(c.get("description") or "")
    if not c["official"] and c["url"] and domains.is_official(c["url"]):
        c["official"] = True
    return c
