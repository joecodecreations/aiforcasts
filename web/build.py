#!/usr/bin/env python3
"""Build the static AIForcasts site into _site/.

    python web/build.py              # production build for https://aiforcasts.com
    BASE_PATH=/aiforcasts python web/build.py   # e.g. for a github.io project URL

Deterministic: the same data/ + content/ + config/ always produce the same files
(the only clock read is BUILD_TIME, used for the "updated" stamp and feeds).
"""
from __future__ import annotations

import hashlib
import html
import importlib.util
import json
import types
import math
import os
import re
import shutil
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

import markdown as md
import yaml
from jinja2 import Environment, FileSystemLoader, select_autoescape

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from pipeline.common import (  # noqa: E402
    CONTENT, DATA, categories, domain_of, load_stories, parse_iso, site_config, story_url,
)
from pipeline.outlook import outlook_for  # noqa: E402

OUT = Path(os.environ["AIF_OUT"]).resolve() if os.environ.get("AIF_OUT") else ROOT / "_site"
WEB = ROOT / "web"
BASE_PATH = os.environ.get("BASE_PATH", "").rstrip("/")
BUILD_TIME = datetime.now(timezone.utc).replace(microsecond=0)
if os.environ.get("BUILD_TIME"):
    BUILD_TIME = parse_iso(os.environ["BUILD_TIME"])

SITE = site_config()
SITE_URL = SITE["url"].rstrip("/") + BASE_PATH
CATS = categories()
CAT = {c["slug"]: c for c in CATS}
PER_PAGE = int(SITE.get("stories_per_page", 30))
TOPIC_MIN = 4  # a tag gets its own /topic/<tag>/ page once it has this many stories

NAME_OVERRIDES = {
    "openai": "OpenAI", "xai": "xAI", "deepmind": "DeepMind", "google-deepmind": "Google DeepMind",
    "nvidia": "Nvidia", "amd": "AMD", "ibm": "IBM", "aws": "AWS", "tsmc": "TSMC", "gpt": "GPT",
    "chatgpt": "ChatGPT", "github": "GitHub", "huggingface": "Hugging Face", "hugging-face": "Hugging Face",
    "deepseek": "DeepSeek", "llama": "Llama", "alphafold": "AlphaFold", "eu": "EU", "ftc": "FTC",
    "fda": "FDA", "nasa": "NASA", "mit": "MIT", "llm": "LLMs", "llms": "LLMs", "agi": "AGI", "imo": "IMO",
}


def load_topic_names() -> dict:
    """Display names from config/entities.yaml if the pipeline provides them."""
    names = dict(NAME_OVERRIDES)
    path = ROOT / "config" / "entities.yaml"
    if not path.exists():
        return names
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError:
        return names
    def visit(node):
        if isinstance(node, dict):
            tag = node.get("tag") or node.get("slug")
            name = node.get("name") or node.get("display")
            if isinstance(tag, str) and isinstance(name, str):
                names.setdefault(tag.lower(), name)
            for v in node.values():
                visit(v)
        elif isinstance(node, list):
            for v in node:
                visit(v)
    visit(data)
    return names


TOPIC_NAMES = load_topic_names()


def topic_name(tag: str) -> str:
    if tag in TOPIC_NAMES:
        return TOPIC_NAMES[tag]
    upper = {"gpt", "ai", "llm", "api", "gpu", "tpu", "imo", "eu", "us", "uk", "agi", "rl", "glm", "xai", "ibm", "amd"}
    keep = {"o1", "o3", "o4", "o4-mini", "o3-mini", "o3-pro"}
    if tag in keep:
        return tag
    parts = tag.split("-")
    # trailing version numbers: gpt-5-2 -> GPT-5.2, claude-sonnet-4-6 -> Claude Sonnet 4.6
    nums = []
    while parts and re.fullmatch(r"\d+", parts[-1]):
        nums.insert(0, parts.pop())
    words = [w.upper() if w in upper else (w if re.match(r"^\d", w) else w.capitalize()) for w in parts]
    name = " ".join(words)
    if nums:
        ver = ".".join(nums)
        if parts and parts[-1] == "gpt":
            name = f"{name}-{ver}"
        elif parts and re.search(r"\d$", parts[-1]):      # qwen3-5 -> Qwen3.5, kimi-k2-5 -> Kimi K2.5
            name = f"{name}.{ver}"
        else:
            name = f"{name} {ver}".strip()
    return name


def topic_slug(tag: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", tag.lower()).strip("-")


# --------------------------------------------------------------------------- helpers

def u(path: str) -> str:
    """Site-relative URL with base path."""
    if path.startswith("http"):
        return path
    return f"{BASE_PATH}{path}"


def abs_url(path: str) -> str:
    if path.startswith("http"):
        return path
    return f"{SITE_URL}{path}"


def fmt_date(dt: datetime, style: str = "long") -> str:
    if style == "short":
        return dt.strftime("%b %-d")
    if style == "day":
        return dt.strftime("%A, %B %-d, %Y")
    if style == "month":
        return dt.strftime("%B %Y")
    return dt.strftime("%b %-d, %Y")


def iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def plain(text: str | None, limit: int | None = None) -> str:
    text = re.sub(r"\s+", " ", (text or "")).strip()
    if limit and len(text) > limit:
        cut = text[:limit].rsplit(" ", 1)[0].rstrip(",;:-–—")
        text = cut + "…"
    return text


def asset_hash(path: Path) -> str:
    return hashlib.sha1(path.read_bytes()).hexdigest()[:10]


def write(rel: str, content: str | bytes) -> None:
    path = OUT / rel.lstrip("/")
    if rel.endswith("/"):
        path = path / "index.html"
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")


def front_matter(text: str) -> tuple[dict, str]:
    if text.startswith("---"):
        _, fm, body = text.split("---", 2)
        return yaml.safe_load(fm) or {}, body.lstrip("\n")
    return {}, text


def render_md(text: str) -> str:
    return md.markdown(text, extensions=["extra", "sane_lists", "smarty", "toc"])


# --------------------------------------------------------------------------- data

def prepare_stories() -> list[dict]:
    stories = []
    for s in load_stories():
        if s.get("category") not in CAT:
            s["category"] = "companies"
        dt = parse_iso(s["date"])
        desc = (s.get("signals") or {}).get("description") or ""
        summary = s.get("summary") or plain(desc, 420) or ""
        sources = []
        for src in s.get("sources") or []:
            if not src.get("url"):
                continue
            sources.append({
                **src,
                "domain": domain_of(src["url"]),
                "publisher": src.get("publisher") or domain_of(src["url"]),
            })
        if not summary:
            pub = sources[0]["publisher"] if sources else "the source"
            summary = f"{plain(s['title'])}. {pub} has the full story; follow the link below to read it."
        thin = not (s.get("summary") or desc)
        img = s.get("image") or None
        if img and not str(img.get("url", "")).startswith("https://"):
            img = None
        hn = (s.get("signals") or {}).get("hn_id")
        o = outlook_for(s)
        s.update({
            "outlook": o,
            "side": o["side"],
            "dt": dt,
            "day": dt.strftime("%Y-%m-%d"),
            "url": story_url(s),
            "cat": CAT[s["category"]],
            "summary_text": summary,
            "teaser": "" if thin else plain(summary, 190),
            "thin": thin,
            "sources": sources,
            "image": img,
            "hn_url": f"https://news.ycombinator.com/item?id={hn}" if hn else None,
            "importance": int(s.get("importance") or 0),
            "updated_dt": parse_iso(s["updated"]) if s.get("updated") else dt,
        })
        stories.append(s)
    stories.sort(key=lambda s: (s["dt"], s["importance"], s["id"]), reverse=True)
    return stories


def load_predictions() -> list[dict]:
    posts = []
    for p in sorted((CONTENT / "predictions").glob("*.md")):
        if p.name.startswith("_"):
            continue
        fm, body = front_matter(p.read_text(encoding="utf-8"))
        if fm.get("draft"):
            continue
        dt = fm.get("date")
        dt = parse_iso(dt) if isinstance(dt, str) else datetime.combine(dt, datetime.min.time(), timezone.utc)
        stem_slug = p.stem[11:] if re.match(r"^\d{4}-\d{2}-\d{2}-", p.stem) else p.stem
        slug = fm.get("slug") or stem_slug
        upd = fm.get("updated")
        upd = (parse_iso(upd) if isinstance(upd, str) else datetime.combine(upd, datetime.min.time(), timezone.utc)) if upd else dt
        posts.append({
            **fm,
            "slug": slug,
            "dt": dt,
            "updated_dt": upd,
            "url": f"/predictions/{slug}/",
            "html": render_md(body),
            "teaser": plain(fm.get("summary") or re.sub(r"<[^>]+>", " ", render_md(body)), 200),
        })
    posts.sort(key=lambda p: p["dt"], reverse=True)
    return posts


def tracker_index() -> list[dict]:
    """[{id, title, short, url}] of the tracked predictions in content/predictions/tracker.yaml."""
    path = CONTENT / "predictions" / "tracker.yaml"
    if not path.exists():
        return []
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return [{"id": x["id"], "title": x["title"], "short": x.get("short") or x["title"], "url": f"/predictions/{x['id']}/"}
            for x in data.get("predictions") or []]


def load_pages() -> list[dict]:
    pages = []
    for p in sorted((CONTENT / "pages").glob("*.md")):
        fm, body = front_matter(p.read_text(encoding="utf-8"))
        pages.append({**fm, "slug": p.stem, "url": f"/{p.stem}/", "html": render_md(body)})
    return pages


def load_digests() -> tuple[dict, dict]:
    days, months = {}, {}
    for p in (DATA / "digests" / "days").glob("*.json"):
        days[p.stem] = json.loads(p.read_text(encoding="utf-8"))
    for p in (DATA / "digests" / "months").glob("*.json"):
        months[p.stem] = json.loads(p.read_text(encoding="utf-8"))
    return days, months


# --------------------------------------------------------------------------- JSON-LD

def org_ld() -> dict:
    return {
        "@type": "Organization",
        "@id": f"{SITE_URL}/#org",
        "name": SITE["name"],
        "url": SITE_URL + "/",
        "logo": {"@type": "ImageObject", "url": abs_url(u(SITE["publisher_logo"])), "width": 512, "height": 512},
    }


def breadcrumbs_ld(items: list[tuple[str, str]]) -> dict:
    return {
        "@type": "BreadcrumbList",
        "itemListElement": [
            {"@type": "ListItem", "position": i + 1, "name": name, "item": abs_url(u(path))}
            for i, (name, path) in enumerate(items)
        ],
    }


def ld(*nodes: dict) -> str:
    data = {"@context": "https://schema.org", "@graph": list(nodes)}
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")


# --------------------------------------------------------------------------- feeds

def rss(title: str, path: str, link: str, description: str, items: list[dict]) -> str:
    out = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom" '
        'xmlns:media="http://search.yahoo.com/mrss/" xmlns:dc="http://purl.org/dc/elements/1.1/">',
        "<channel>",
        f"<title>{xml_escape(title)}</title>",
        f"<link>{xml_escape(abs_url(u(link)))}</link>",
        f'<atom:link href="{xml_escape(abs_url(u(path)))}" rel="self" type="application/rss+xml"/>',
        f"<description>{xml_escape(description)}</description>",
        f"<language>{SITE.get('language', 'en-US')}</language>",
        f"<lastBuildDate>{format_datetime(BUILD_TIME)}</lastBuildDate>",
        "<ttl>240</ttl>",
        f"<image><url>{xml_escape(abs_url(u(SITE['publisher_logo'])))}</url><title>{xml_escape(title)}</title>"
        f"<link>{xml_escape(abs_url(u(link)))}</link></image>",
    ]
    for it in items:
        out.append("<item>")
        out.append(f"<title>{xml_escape(it['title'])}</title>")
        out.append(f"<link>{xml_escape(abs_url(u(it['url'])))}</link>")
        out.append(f'<guid isPermaLink="true">{xml_escape(abs_url(u(it["url"])))}</guid>')
        out.append(f"<pubDate>{format_datetime(it['dt'])}</pubDate>")
        if it.get("category_name"):
            out.append(f"<category>{xml_escape(it['category_name'])}</category>")
        out.append(f"<dc:creator>{xml_escape(SITE['name'])}</dc:creator>")
        out.append(f"<description>{xml_escape(it['description_html'])}</description>")
        if it.get("image"):
            out.append(f'<media:content url="{xml_escape(it["image"])}" medium="image"/>')
        out.append("</item>")
    out += ["</channel>", "</rss>"]
    return "\n".join(out) + "\n"


def story_feed_item(s: dict) -> dict:
    parts = [f"<p>{html.escape(s['summary_text'])}</p>"]
    if s.get("key_points"):
        parts.append("<ul>" + "".join(f"<li>{html.escape(k)}</li>" for k in s["key_points"]) + "</ul>")
    if s.get("why_it_matters"):
        parts.append(f"<p><strong>Why it matters:</strong> {html.escape(s['why_it_matters'])}</p>")
    if s["sources"]:
        links = ", ".join(
            f'<a href="{html.escape(src["url"])}">{html.escape(src["publisher"])}</a>' for src in s["sources"]
        )
        parts.append(f"<p>Sources: {links}</p>")
    return {
        "title": s["title"], "url": s["url"], "dt": s["dt"], "category_name": s["cat"]["name"],
        "description_html": "".join(parts), "image": (s["image"] or {}).get("url"),
    }


def json_feed(title: str, path: str, link: str, items: list[dict]) -> str:
    feed = {
        "version": "https://jsonfeed.org/version/1.1",
        "title": title,
        "home_page_url": abs_url(u(link)),
        "feed_url": abs_url(u(path)),
        "description": SITE["description"],
        "icon": abs_url(u(SITE["publisher_logo"])),
        "language": SITE.get("language", "en-US"),
        "items": [
            {
                "id": abs_url(u(s["url"])),
                "url": abs_url(u(s["url"])),
                "title": s["title"],
                "summary": s["teaser"],
                "content_text": s["summary_text"] + (f"\n\nWhy it matters: {s['why_it_matters']}" if s.get("why_it_matters") else ""),
                "date_published": iso(s["dt"]),
                "date_modified": iso(s["updated_dt"]),
                "tags": [s["cat"]["name"]] + list(s.get("tags") or []),
                **({"image": s["image"]["url"]} if s.get("image") else {}),
                "external_url": s["sources"][0]["url"] if s["sources"] else None,
            }
            for s in items
        ],
    }
    return json.dumps(feed, ensure_ascii=False, indent=1) + "\n"


# --------------------------------------------------------------------------- build


SIDES = {
    "good": {"key": "good", "label": "Good AI", "long": "Good AI outcomes", "tagline": "Toward a better future: cures, discoveries, abundance, safety wins",
             "color": "#0f9d76", "path": "/good/"},
    "bad": {"key": "bad", "label": "Bad AI", "long": "Bad AI outcomes", "tagline": "Toward a worse future: weapons, surveillance, scams, job loss, loss of control",
            "color": "#d6453d", "path": "/bad/"},
}
WINDOWS = [("7d", "Last 7 days", 7), ("30d", "Last 30 days", 30), ("60d", "Last 60 days", 60),
           ("6m", "Last 6 months", 182), ("1y", "Last year", 365), ("5y", "Last 5 years", 1826)]


def _split(items: list[dict]) -> dict:
    g = sum(1 for s in items if s["side"] == "good")
    b = len(items) - g
    n = len(items)
    return {"good": g, "bad": b, "total": n,
            "good_pct": round(100 * g / n, 1) if n else None,
            "bad_pct": round(100 * b / n, 1) if n else None,
            "avg_score": round(sum(s["outlook"]["score"] for s in items) / n, 1) if n else None}


def outlook_summary(stories: list[dict], by_cat: dict, topics: dict) -> dict:
    """Everything the side switch, the Good/Bad hubs and the /data/ page show. Written to /data/outlook.json."""
    end = BUILD_TIME
    windows = []
    for key, label, days in WINDOWS:
        cur = [s for s in stories if s["dt"] > end - timedelta(days=days)]
        prev = [s for s in stories if end - timedelta(days=2 * days) < s["dt"] <= end - timedelta(days=days)]
        w = {"key": key, "label": label, "days": days, **_split(cur)}
        ps = _split(prev)
        w["prev_good_pct"] = ps["good_pct"]
        w["delta"] = round(w["good_pct"] - ps["good_pct"], 1) if w["good_pct"] is not None and ps["good_pct"] is not None else None
        windows.append(w)
    total = {"key": "all", "label": "All time", **_split(stories)}

    daily_map: dict[str, list[int]] = {}
    for s in stories:
        row = daily_map.setdefault(s["day"], [0, 0, 0])
        row[0 if s["side"] == "good" else 1] += 1
        row[2] += s["outlook"]["score"]
    daily = []
    if stories:
        d0 = datetime.strptime(stories[-1]["day"], "%Y-%m-%d")
        d1 = datetime.strptime(stories[0]["day"], "%Y-%m-%d")
        d = d0
        while d <= d1:
            k = d.strftime("%Y-%m-%d")
            g, b, sc = daily_map.get(k, [0, 0, 0])
            daily.append([k, g, b, sc])
            d += timedelta(days=1)

    cats_out = []
    for c in CATS:
        items = by_cat.get(c["slug"]) or []
        if not items:
            continue
        recent = [s for s in items if s["dt"] > end - timedelta(days=30)]
        cats_out.append({"slug": c["slug"], "name": c["name"], "short": c["short"], "color": c["color"],
                         **_split(items), "d30": _split(recent),
                         "url": u(f"/category/{c['slug']}/"), "good_url": u(f"/good/{c['slug']}/"),
                         "bad_url": u(f"/bad/{c['slug']}/")})

    topics_out = []
    for slug, items in sorted(topics.items(), key=lambda kv: -len(kv[1]))[:48]:
        topics_out.append({"slug": slug, "name": topic_name(slug), **_split(items), "url": u(f"/topic/{slug}/")})

    def mini(s: dict) -> dict:
        return {"d": s["day"], "t": s["title"], "u": u(s["url"]), "side": s["side"], "score": s["outlook"]["score"],
                "why": s["outlook"].get("why") or "", "by": s["outlook"].get("by"), "c": s["category"],
                "imp": s["importance"], "img": (s.get("image") or {}).get("url")}

    notable = sorted(stories, key=lambda s: (s["importance"] + abs(s["outlook"]["score"]) / 4, s["dt"]), reverse=True)[:500]
    notable.sort(key=lambda s: s["dt"])
    last30 = [s for s in stories if s["dt"] > end - timedelta(days=30)]
    rank = lambda s: abs(s["outlook"]["score"]) * (1 + s["importance"] / 100)  # noqa: E731
    best = sorted([s for s in last30 if s["side"] == "good"], key=rank, reverse=True)[:6]
    worst = sorted([s for s in last30 if s["side"] == "bad"], key=rank, reverse=True)[:6]
    by_method = defaultdict(int)
    for s in stories:
        by_method[s["outlook"].get("by") or "rules"] += 1
    return {
        "generated": iso(BUILD_TIME), "first_day": stories[-1]["day"] if stories else None,
        "latest_day": stories[0]["day"] if stories else None,
        "sides": SIDES, "total": total, "windows": windows,
        "daily_fields": ["day", "good", "bad", "score_sum"], "daily": daily,
        "categories": cats_out, "topics": topics_out,
        "notable": [mini(s) for s in notable],
        "extremes": {"good": [mini(s) for s in best], "bad": [mini(s) for s in worst]},
        "method": dict(by_method),
    }



def prediction_signals(p: dict, stories: list[dict]) -> list[dict]:
    """For each call in a prediction's front matter, what the news on this site shows: matching stories in
    the last 30 days vs the 30 before, the last 12 months by month, the Bad AI share, and the latest matches."""
    end = BUILD_TIME
    months = []
    y, m = end.year, end.month
    for _ in range(12):
        months.append(f"{y:04d}-{m:02d}")
        y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    months.reverse()
    texts = [(s, f" {s['title']} {s['summary_text']} {' '.join(s.get('tags') or [])} ".lower()) for s in stories]
    out = []
    for call in p.get("calls") or []:
        terms = [str(x).lower() for x in call.get("watch") or [] if str(x).strip()]
        rx = re.compile(r"(?<![a-z0-9])(?:" + "|".join(re.escape(x) for x in terms) + r")(?:s|es|ed|ing)?(?![a-z0-9])") if terms else None
        cats_watch = set(call.get("cats") or [])
        hits = [s for s, txt in texts if (rx and rx.search(txt)) or s["category"] in cats_watch]
        d30 = [s for s in hits if s["dt"] > end - timedelta(days=30)]
        p30 = [s for s in hits if end - timedelta(days=60) < s["dt"] <= end - timedelta(days=30)]
        d90 = [s for s in hits if s["dt"] > end - timedelta(days=90)]
        by_month = defaultdict(int)
        for s in hits:
            by_month[s["day"][:7]] += 1
        series = [by_month.get(mo, 0) for mo in months]
        peak = max(series) or 1
        bars = [{"m": mo, "n": n, "h": round(100 * n / peak)} for mo, n in zip(months, series)]
        bad90 = sum(1 for s in d90 if s["side"] == "bad")
        latest = sorted(d90 or hits, key=lambda s: (s["side"] == "bad", s["importance"], s["dt"]), reverse=True)[:3]
        latest.sort(key=lambda s: s["dt"], reverse=True)
        out.append({**call, "n30": len(d30), "p30": len(p30), "total": len(hits), "bars": bars,
                    "trend": (len(d30) - len(p30)), "bad_pct90": round(100 * bad90 / len(d90)) if d90 else None,
                    "n90": len(d90), "latest": latest,
                    "search": u("/search/") + "?q=" + (terms[0] if terms else "")})
    return out


def main() -> None:
    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)

    stories = prepare_stories()
    predictions = load_predictions()
    pages = load_pages()
    day_digests, month_digests = load_digests()

    # Static assets with content hashes for cache busting.
    shutil.copytree(WEB / "static", OUT / "static")
    css_v = asset_hash(WEB / "static/css/site.css")
    js_v = asset_hash(WEB / "static/js/site.js")

    env = Environment(
        loader=FileSystemLoader(WEB / "templates"),
        autoescape=select_autoescape(["html"]),
        trim_blocks=True,
        lstrip_blocks=True,
    )
    by_cat: dict[str, list[dict]] = defaultdict(list)
    by_day: dict[str, list[dict]] = defaultdict(list)
    by_month: dict[str, list[dict]] = defaultdict(list)
    for s in stories:
        by_cat[s["category"]].append(s)
        by_day[s["day"]].append(s)
        by_month[s["day"][:7]].append(s)

    by_tag: dict[str, list[dict]] = defaultdict(list)
    for s in stories:
        for tag in dict.fromkeys(s.get("tags") or []):
            if topic_slug(tag):
                by_tag[topic_slug(tag)].append(s)
    topics = {tg: items for tg, items in by_tag.items() if len(items) >= TOPIC_MIN}
    latest_dt = stories[0]["dt"] if stories else BUILD_TIME
    week = [s for s in stories if s["dt"] >= latest_dt - timedelta(days=7)]
    trend_counts: dict[str, int] = defaultdict(int)
    for s in week:
        for tag in s.get("tags") or []:
            if topic_slug(tag) in topics:
                trend_counts[topic_slug(tag)] += 1
    trending = sorted(trend_counts, key=lambda k: (-trend_counts[k], k))[:14]
    cat_counts = {c["slug"]: len(by_cat[c["slug"]]) for c in CATS}
    nav_cats = CATS
    outlook = outlook_summary(stories, by_cat, topics)
    win = {w["key"]: w for w in outlook["windows"]}

    env.globals.update(
        site=SITE, u=u, abs_url=abs_url, fmt_date=fmt_date, iso=iso, plain=plain,
        cats=nav_cats, cat_counts=cat_counts, css_v=css_v, js_v=js_v,
        build_time=BUILD_TIME, latest_dt=latest_dt, year=BUILD_TIME.year,
        total_stories=len(stories), has_predictions=bool(predictions),
        topics=topics, topic_name=topic_name, topic_slug=topic_slug, trending=trending,
        outlook=outlook, sides=SIDES, win=win,
    )

    def render(tpl: str, out_path: str, **ctx) -> None:
        ctx.setdefault("canonical", abs_url(u(out_path)))
        write(out_path, env.get_template(tpl).render(path=out_path, **ctx))

    # ---- story pages
    for s in stories:
        same_cat = [x for x in by_cat[s["category"]] if x["id"] != s["id"]]
        # nearest in time within the category
        related = sorted(same_cat, key=lambda x: abs((x["dt"] - s["dt"]).total_seconds()))[:4]
        same_day = [x for x in by_day[s["day"]] if x["id"] != s["id"]][:6]
        desc = plain(s["summary_text"], 158)
        article = {
            "@type": "NewsArticle",
            "@id": abs_url(u(s["url"])) + "#article",
            "headline": s["title"][:110],
            "description": desc,
            "datePublished": iso(s["dt"]),
            "dateModified": iso(s["updated_dt"]),
            "articleSection": s["cat"]["name"],
            "keywords": ", ".join([s["cat"]["name"]] + list(s.get("tags") or [])),
            "mainEntityOfPage": abs_url(u(s["url"])),
            "author": {"@id": f"{SITE_URL}/#org"},
            "publisher": {"@id": f"{SITE_URL}/#org"},
            "isAccessibleForFree": True,
            "citation": [src["url"] for src in s["sources"]],
            "isBasedOn": s["sources"][0]["url"] if s["sources"] else None,
        }
        if s["image"]:
            article["image"] = [s["image"]["url"]]
        else:
            article["image"] = [abs_url(u(f"/static/img/og-{s['category']}.png"))]
        crumbs = breadcrumbs_ld([("Home", "/"), (s["cat"]["name"], f"/category/{s['category']}/"), (s["title"], s["url"])])
        render(
            "story.html", s["url"], s=s, related=related, same_day=same_day,
            title=s["title"], description=desc,
            og_image=(s["image"] or {}).get("url") or abs_url(u(f"/static/img/og-{s['category']}.png")),
            og_type="article", jsonld=ld(org_ld(), article, crumbs),
        )

    # ---- category pages (paginated)
    for c in CATS:
        items = by_cat[c["slug"]]
        pages_n = max(1, math.ceil(len(items) / PER_PAGE))
        for n in range(1, pages_n + 1):
            chunk = items[(n - 1) * PER_PAGE: n * PER_PAGE]
            path = f"/category/{c['slug']}/" if n == 1 else f"/category/{c['slug']}/page/{n}/"
            latest3 = items[:3]
            faq = []
            if latest3:
                faq.append({
                    "q": f"What is the latest AI news in {c['name'].lower()}?",
                    "a": " ".join(f"{fmt_date(x['dt'])}: {x['title']}." for x in latest3),
                })
            faq.append({
                "q": f"How often is the {c['name']} page updated?",
                "a": f"{SITE['name']} checks its sources three times a day and adds new {c['name'].lower()} stories as they are published. Each story links to the original reporting.",
            })
            nodes = [
                org_ld(),
                {
                    "@type": "CollectionPage", "@id": abs_url(u(path)), "name": f"{c['name']} — AI news",
                    "description": c["description"], "isPartOf": {"@id": f"{SITE_URL}/#website"},
                    "mainEntity": {
                        "@type": "ItemList",
                        "itemListElement": [
                            {"@type": "ListItem", "position": i + 1, "url": abs_url(u(x["url"])), "name": x["title"]}
                            for i, x in enumerate(chunk[:20])
                        ],
                    },
                },
                breadcrumbs_ld([("Home", "/"), (c["name"], f"/category/{c['slug']}/")]),
            ]
            if n == 1:
                nodes.append({
                    "@type": "FAQPage",
                    "mainEntity": [
                        {"@type": "Question", "name": f["q"], "acceptedAnswer": {"@type": "Answer", "text": f["a"]}}
                        for f in faq
                    ],
                })
            render(
                "category.html", path, c=c, items=chunk, page=n, pages=pages_n, faq=faq if n == 1 else [],
                title=f"{c['name']} — AI news" + (f" (page {n})" if n > 1 else ""),
                description=c["description"], og_image=abs_url(u(f"/static/img/og-{c['slug']}.png")),
                jsonld=ld(*nodes), feed_path=f"/category/{c['slug']}/feed.xml",
                noindex=False,
            )
        feed_items = [story_feed_item(x) for x in items[:50]]
        write(f"/category/{c['slug']}/feed.xml", rss(
            f"{SITE['name']} — {c['name']}", f"/category/{c['slug']}/feed.xml", f"/category/{c['slug']}/",
            c["description"], feed_items))

    # ---- topic pages (entity tags with enough stories)
    for tg, items in topics.items():
        name = topic_name(tg)
        pages_n = max(1, math.ceil(len(items) / PER_PAGE))
        cat_mix = sorted(((CAT[k], sum(1 for x in items if x["category"] == k)) for k in CAT), key=lambda t: -t[1])
        for n in range(1, pages_n + 1):
            chunk = items[(n - 1) * PER_PAGE: n * PER_PAGE]
            path = f"/topic/{tg}/" if n == 1 else f"/topic/{tg}/page/{n}/"
            faq = []
            if n == 1:
                faq = [{
                    "q": f"What is the latest news about {name}?",
                    "a": " ".join(f"{fmt_date(x['dt'])}: {x['title']}." for x in items[:3]),
                }, {
                    "q": f"How many {name} stories has {SITE['name']} covered?",
                    "a": f"{len(items)} stories since {fmt_date(items[-1]['dt'])}, across "
                         + ", ".join(f"{c['name'].lower()} ({k})" for c, k in cat_mix if k)[:300] + ".",
                }]
            nodes = [
                org_ld(),
                {"@type": "CollectionPage", "@id": abs_url(u(path)), "name": f"{name} news",
                 "about": {"@type": "Thing", "name": name},
                 "mainEntity": {"@type": "ItemList", "itemListElement": [
                     {"@type": "ListItem", "position": i + 1, "url": abs_url(u(x["url"])), "name": x["title"]}
                     for i, x in enumerate(chunk[:20])]}},
                breadcrumbs_ld([("Home", "/"), ("Topics", "/topics/"), (name, f"/topic/{tg}/")]),
            ]
            if faq:
                nodes.append({"@type": "FAQPage", "mainEntity": [
                    {"@type": "Question", "name": f["q"], "acceptedAnswer": {"@type": "Answer", "text": f["a"]}}
                    for f in faq]})
            render(
                "topic.html", path, tg=tg, name=name, items=chunk, page=n, pages=pages_n, faq=faq,
                cat_mix=[cm for cm in cat_mix if cm[1]], count=len(items),
                title=f"{name} news" + (f" (page {n})" if n > 1 else ""),
                description=f"The latest {name} news in AI, summarized: {len(items)} stories with links to the original reporting, updated three times a day.",
                og_image=abs_url(u(SITE["og_default"])), jsonld=ld(*nodes),
            )
    topic_list = sorted(topics, key=lambda k: (-len(topics[k]), k))
    render("topics.html", "/topics/", topic_list=topic_list,
           title="AI news by topic", description="AI news by company, model, product and person.",
           og_image=abs_url(u(SITE["og_default"])), jsonld=ld(org_ld()))

    # ---- archive: days and months
    months_sorted = sorted(by_month, reverse=True)
    for m in months_sorted:
        mdt = datetime.strptime(m, "%Y-%m").replace(tzinfo=timezone.utc)
        items = by_month[m]
        days_in = sorted({x["day"] for x in items}, reverse=True)
        top = sorted(items, key=lambda x: (x["importance"], x["dt"]), reverse=True)[:10]
        digest = month_digests.get(m)
        cat_mix = sorted(((CAT[k], len([x for x in items if x["category"] == k])) for k in CAT), key=lambda t: -t[1])
        path = f"/archive/{m[:4]}/{m[5:]}/"
        render(
            "month.html", path, month=m, mdt=mdt, items=items, days=days_in, by_day=by_day, top=top,
            digest=digest, cat_mix=[cm for cm in cat_mix if cm[1]],
            title=f"AI news in {fmt_date(mdt, 'month')}", description=(
                plain(digest.get("intro"), 158) if digest else
                f"Every AI story from {fmt_date(mdt, 'month')}, by field: {len(items)} stories summarized with links to the original reporting."),
            og_image=abs_url(u("/static/img/og-default.png")),
            jsonld=ld(org_ld(), breadcrumbs_ld([("Home", "/"), ("Archive", "/archive/"), (fmt_date(mdt, "month"), path)])),
        )
    for d, items in by_day.items():
        ddt = datetime.strptime(d, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        digest = day_digests.get(d)
        ranked = sorted(items, key=lambda x: (x["importance"], x["dt"]), reverse=True)
        grouped = [(c, [x for x in ranked if x["category"] == c["slug"]]) for c in CATS]
        path = f"/archive/{d[:4]}/{d[5:7]}/{d[8:]}/"
        all_days = sorted(by_day)
        i = all_days.index(d)
        render(
            "day.html", path, day=d, ddt=ddt, items=ranked, grouped=[g for g in grouped if g[1]], digest=digest,
            prev_day=all_days[i - 1] if i > 0 else None, next_day=all_days[i + 1] if i + 1 < len(all_days) else None,
            title=(digest or {}).get("title") or f"AI news on {fmt_date(ddt, 'day')}",
            description=plain((digest or {}).get("intro"), 158) or
            f"{len(items)} AI stories from {fmt_date(ddt, 'day')}: " + "; ".join(x["title"] for x in ranked[:3]),
            og_image=abs_url(u("/static/img/og-default.png")),
            jsonld=ld(org_ld(), breadcrumbs_ld([("Home", "/"), ("Archive", "/archive/"),
                                                (fmt_date(ddt, "month"), f"/archive/{d[:4]}/{d[5:7]}/"), (fmt_date(ddt), path)])),
        )
    render(
        "archive.html", "/archive/", months=months_sorted, by_month=by_month, month_digests=month_digests,
        title="AI news archive", description="Every AI story on AIForcasts, month by month.",
        og_image=abs_url(u("/static/img/og-default.png")), jsonld=ld(org_ld()),
    )

    # ---- predictions
    for p in predictions:
        posting = {
            "@type": "BlogPosting", "headline": p["title"], "datePublished": iso(p["dt"]),
            "dateModified": iso(p["updated_dt"]), "description": p["teaser"],
            "mainEntityOfPage": abs_url(u(p["url"])),
            "author": {"@type": "Person", "name": p.get("author", "Joey Sanchez")},
            "publisher": {"@id": f"{SITE_URL}/#org"},
            "image": [abs_url(u(p.get("image") or "/static/img/og-predictions.png"))],
        }
        if p.get("subtitle"):
            posting["alternativeHeadline"] = p["subtitle"]
        calls = prediction_signals(p, stories)
        areas = list(dict.fromkeys(c.get("area") or "Other" for c in calls))
        tracked = [x for x in tracker_index() if x["id"] in (p.get("tracks") or []) or "all" in (p.get("tracks") or [])]
        render(
            "prediction.html", p["url"], p=p, calls=calls, areas=areas, tracked=tracked,
            others=[x for x in predictions if x["slug"] != p["slug"]][:4],
            title=p["title"], description=p["teaser"], og_type="article",
            og_image=abs_url(u(p.get("image") or "/static/img/og-predictions.png")),
            jsonld=ld(org_ld(), posting, breadcrumbs_ld([("Home", "/"), ("Predictions", "/predictions/"), (p["title"], p["url"])])),
        )
    # /predictions/ itself (the tracker) and /predictions/<id>/ are built by web/pages_predictions.py
    write("/predictions/feed.xml", rss(
        f"{SITE['name']} — Predictions", "/predictions/feed.xml", "/predictions/",
        "Forecasts on where AI is heading.",
        [{"title": p["title"], "url": p["url"], "dt": p["dt"], "category_name": "Predictions",
          "description_html": p["html"], "image": None} for p in predictions[:30]]))

    # ---- static pages
    for pg in pages:
        render("page.html", pg["url"], pg=pg, title=pg.get("title", pg["slug"].title()),
               description=pg.get("description", SITE["description"]),
               og_image=abs_url(u("/static/img/og-default.png")), jsonld=ld(org_ld()))

    # ---- Good AI / Bad AI hubs, side feeds and per-field side pages
    write("/data/outlook.json", json.dumps(outlook, ensure_ascii=False, separators=(",", ":")))
    week_start = BUILD_TIME - timedelta(days=7)
    side_rank = lambda s: abs(s["outlook"]["score"]) * (1 + s["importance"] / 100)  # noqa: E731
    side_urls: list[tuple[str, datetime, str]] = []
    for side, sm in SIDES.items():
        other = SIDES["bad" if side == "good" else "good"]
        items = [s for s in stories if s["side"] == side]
        top_week = sorted([s for s in items if s["dt"] >= week_start], key=side_rank, reverse=True)[:7]
        groups = [(None, items)] + [(c, [s for s in by_cat[c["slug"]] if s["side"] == side]) for c in CATS]
        for c, group in groups:
            if not group:
                continue
            base = f"/{side}/" if c is None else f"/{side}/{c['slug']}/"
            pages_n = max(1, math.ceil(len(group) / PER_PAGE))
            name = sm["label"] if c is None else f"{sm['label']}: {c['name']}"
            desc = (f"{sm['long']} in AI news: {sm['tagline'].lower()}. {len(group):,} stories, summarized with links to the sources."
                    if c is None else
                    f"{c['name']} AI news that points toward {'a better' if side == 'good' else 'a worse'} future. {len(group):,} stories, summarized with links to the sources.")
            for n in range(1, pages_n + 1):
                chunk = group[(n - 1) * PER_PAGE: n * PER_PAGE]
                path = base if n == 1 else f"{base}page/{n}/"
                crumbs = [("Home", "/"), (sm["label"], f"/{side}/")] + ([(c["name"], base)] if c else [])
                nodes = [org_ld(), {
                    "@type": "CollectionPage", "@id": abs_url(u(path)), "name": f"{name} — AI news",
                    "description": desc, "isPartOf": {"@id": f"{SITE_URL}/#website"},
                    "mainEntity": {"@type": "ItemList", "itemListElement": [
                        {"@type": "ListItem", "position": i + 1, "url": abs_url(u(x["url"])), "name": x["title"]}
                        for i, x in enumerate(chunk[:20])]},
                }, breadcrumbs_ld(crumbs)]
                cat_split = None
                if c is not None:
                    cat_split = next((x for x in outlook["categories"] if x["slug"] == c["slug"]), None)
                render("side.html", path, side=sm, other=other, c=c, items=chunk, page=n, pages=pages_n,
                       base=base, count=len(group), top_week=top_week if (c is None and n == 1) else [],
                       cat_split=cat_split, title=f"{name} — AI news" + (f" (page {n})" if n > 1 else ""),
                       description=desc, og_image=abs_url(u(f"/static/img/og-{side}.png")), jsonld=ld(*nodes),
                       feed_path=f"/{side}/feed.xml", body_side=side)
            side_urls.append((base, group[0]["dt"], "daily"))
        write(f"/{side}/feed.xml", rss(f"{SITE['name']} — {sm['long']}", f"/{side}/feed.xml", f"/{side}/",
                                       f"{sm['long']} in AI news: {sm['tagline'].lower()}.",
                                       [story_feed_item(x) for x in items[:60]]))

    # ---- page modules: web/pages_*.py each define build(ctx) (the /data/ and /superintelligence/ pages)
    ctx = types.SimpleNamespace(
        env=env, render=render, write=write, stories=stories, cats=CATS, cat=CAT, by_cat=by_cat,
        by_day=by_day, by_month=by_month, topics=topics, topic_name=topic_name, topic_slug=topic_slug,
        outlook=outlook, sides=SIDES, site=SITE, site_url=SITE_URL, build_time=BUILD_TIME, root=ROOT,
        out=OUT, web=WEB, data=DATA, u=u, abs_url=abs_url, ld=ld, org_ld=org_ld, breadcrumbs_ld=breadcrumbs_ld,
        fmt_date=fmt_date, iso=iso, plain=plain, rss=rss, story_feed_item=story_feed_item, asset_hash=asset_hash,
        sitemap=[], llms=[], home={}, predictions=predictions,
    )
    for mod_path in sorted(WEB.glob("pages_*.py")):
        spec = importlib.util.spec_from_file_location(f"aif_{mod_path.stem}", mod_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        mod.build(ctx)
    # Until the chart modules exist, keep the nav links working with a simple page.
    for path, name, desc in (("/data/", "Good AI vs Bad AI, by the numbers", "Charts of the Good AI vs Bad AI split are being built."),
                             ("/superintelligence/", "Superintelligence watch", "Charts of AI growth toward superintelligence are being built."),
                             ("/benchmarks/", "AI benchmarks", "Charts of AI benchmark scores, including legal benchmarks, are being built.")):
        if not (OUT / path.strip("/") / "index.html").exists():
            pg = {"title": name, "slug": path.strip("/"), "url": path,
                  "html": f"<p>{desc} Check back later today.</p><p>All time so far: {outlook['total']['good_pct']}% of "
                          f"{outlook['total']['total']:,} stories lean Good AI and {outlook['total']['bad_pct']}% lean Bad AI. "
                          f"Raw numbers: <a href=\"{u('/data/outlook.json')}\">outlook.json</a>.</p>"}
            render("page.html", path, pg=pg, title=name, description=desc, noindex=True,
                   og_image=abs_url(u("/static/img/og-default.png")), jsonld=ld(org_ld()))

    # ---- home
    window = [s for s in stories if s["dt"] >= latest_dt - timedelta(hours=36)]
    if len(window) < 8:
        window = [s for s in stories if s["dt"] >= latest_dt - timedelta(hours=96)]
    top = sorted(window, key=lambda x: (x["importance"], x["dt"]), reverse=True)[: int(SITE.get("home_top_count", 8))]
    top_ids = {x["id"] for x in top}
    latest = [s for s in stories if s["id"] not in top_ids][:24]
    cat_rows = [(c, by_cat[c["slug"]][:4]) for c in CATS if by_cat[c["slug"]]]
    latest_day = stories[0]["day"] if stories else None
    website = {
        "@type": "WebSite", "@id": f"{SITE_URL}/#website", "name": SITE["name"], "url": SITE_URL + "/",
        "description": SITE["description"], "publisher": {"@id": f"{SITE_URL}/#org"},
        "inLanguage": SITE.get("language", "en-US"),
        "potentialAction": {
            "@type": "SearchAction",
            "target": {"@type": "EntryPoint", "urlTemplate": abs_url(u("/search/")) + "?q={search_term_string}"},
            "query-input": "required name=search_term_string",
        },
    }
    render(
        "home.html", "/", top=top, latest=latest, cat_rows=cat_rows, predictions=predictions[:3],
        latest_day=latest_day, day_digest=day_digests.get(latest_day) if latest_day else None,
        months=months_sorted[:12], by_month=by_month,
        title=f"{SITE['name']} — AI news by field, summarized daily", description=SITE["description"],
        og_image=abs_url(u(SITE["og_default"])), jsonld=ld(org_ld(), website), home=True,
        feed_path="/feed.xml", glance=ctx.home, side_top={
            sd: sorted([s for s in stories if s["side"] == sd and s["dt"] >= week_start], key=side_rank, reverse=True)[:4]
            for sd in SIDES},
    )

    # ---- search, 404
    render("search.html", "/search/", title="Search AI news", description="Search every AIForcasts story.",
           og_image=abs_url(u(SITE["og_default"])), jsonld=ld(org_ld()), noindex=True)
    write("/404.html", env.get_template("404.html").render(
        path="/404.html", canonical=abs_url(u("/404.html")), title="Page not found", description="",
        og_image=abs_url(u(SITE["og_default"])), jsonld=ld(org_ld()), noindex=True, recent=stories[:6]))
    index = [
        {"t": s["title"], "u": s["url"], "c": s["category"], "d": s["day"], "s": plain(s["summary_text"], 170),
         "g": " ".join(s.get("tags") or [])}
        for s in stories
    ]
    write("/search-index.json", json.dumps(index, ensure_ascii=False, separators=(",", ":")))

    # ---- feeds
    write("/feed.xml", rss(SITE["name"], "/feed.xml", "/", SITE["description"],
                           [story_feed_item(s) for s in stories[:60]]))
    write("/feed.json", json_feed(SITE["name"], "/feed.json", "/", stories[:60]))

    # ---- sitemaps, robots, llms.txt
    urls: list[tuple[str, datetime, str]] = [("/", BUILD_TIME, "hourly"), ("/predictions/", BUILD_TIME, "weekly"),
                                             ("/archive/", BUILD_TIME, "daily")]
    for c in CATS:
        if by_cat[c["slug"]]:
            urls.append((f"/category/{c['slug']}/", by_cat[c["slug"]][0]["dt"], "daily"))
    urls.extend(side_urls)
    urls.extend(ctx.sitemap)
    for m in months_sorted:
        urls.append((f"/archive/{m[:4]}/{m[5:]}/", by_month[m][0]["updated_dt"], "weekly"))
    for d, items in by_day.items():
        urls.append((f"/archive/{d[:4]}/{d[5:7]}/{d[8:]}/", max(x["updated_dt"] for x in items), "monthly"))
    urls.append(("/topics/", BUILD_TIME, "daily"))
    for tg, items in topics.items():
        urls.append((f"/topic/{tg}/", items[0]["updated_dt"], "daily"))
    for p in predictions:
        urls.append((p["url"], p["updated_dt"], "monthly"))
    for pg in pages:
        urls.append((pg["url"], BUILD_TIME, "yearly"))
    for s in stories:
        urls.append((s["url"], s["updated_dt"], "monthly"))
    sm = ['<?xml version="1.0" encoding="UTF-8"?>',
          '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
    for path, dt, freq in urls:
        sm.append(f"<url><loc>{xml_escape(abs_url(u(path)))}</loc><lastmod>{iso(dt)}</lastmod>"
                  f"<changefreq>{freq}</changefreq></url>")
    sm.append("</urlset>")
    write("/sitemap.xml", "\n".join(sm) + "\n")

    # Google News sitemap: articles from the last 48 hours only.
    recent = [s for s in stories if s["dt"] >= BUILD_TIME - timedelta(hours=48)]
    if not recent and stories:   # an empty urlset is invalid for Search Console: use the newest 48 h we have
        recent = [s for s in stories if s["dt"] >= stories[0]["dt"] - timedelta(hours=48)]
    recent = recent[:1000]
    nsm = ['<?xml version="1.0" encoding="UTF-8"?>',
           '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" '
           'xmlns:news="http://www.google.com/schemas/sitemap-news/0.9">']
    for s in recent:
        nsm.append(
            f"<url><loc>{xml_escape(abs_url(u(s['url'])))}</loc><news:news><news:publication>"
            f"<news:name>{xml_escape(SITE['name'])}</news:name><news:language>en</news:language>"
            f"</news:publication><news:publication_date>{iso(s['dt'])}</news:publication_date>"
            f"<news:title>{xml_escape(s['title'])}</news:title></news:news></url>")
    nsm.append("</urlset>")
    write("/news-sitemap.xml", "\n".join(nsm) + "\n")

    write("/robots.txt", "\n".join([
        "# AIForcasts welcomes search engines and AI answer engines.",
        "User-agent: *",
        "Allow: /",
        "Disallow: /search/",
        "",
        "User-agent: GPTBot", "Allow: /", "",
        "User-agent: OAI-SearchBot", "Allow: /", "",
        "User-agent: ChatGPT-User", "Allow: /", "",
        "User-agent: ClaudeBot", "Allow: /", "",
        "User-agent: Claude-SearchBot", "Allow: /", "",
        "User-agent: PerplexityBot", "Allow: /", "",
        "User-agent: Google-Extended", "Allow: /", "",
        "User-agent: Applebot-Extended", "Allow: /", "",
        f"Sitemap: {abs_url(u('/sitemap.xml'))}",
        f"Sitemap: {abs_url(u('/news-sitemap.xml'))}",
        "",
    ]))

    llms = [
        f"# {SITE['name']}",
        "",
        f"> {SITE['description']}",
        "",
        "Every story page has a plain-English summary, key points, why it matters, and links to the original sources. "
        "Pages are static HTML with schema.org NewsArticle markup. Updated three times a day.",
        "",
        "## Sections",
        "",
        f"- [Latest AI news]({abs_url(u('/'))}): top stories and the newest summaries",
        f"- [Predictions]({abs_url(u('/predictions/'))}): Joey Sanchez's tracked AI predictions (job loss, a market crash, foreclosures, home prices, hacking, superintelligence) with confidence levels and the news behind each",
        f"- [Archive]({abs_url(u('/archive/'))}): every day and month since {months_sorted[-1] if months_sorted else ''}",
        f"- [RSS feed]({abs_url(u('/feed.xml'))}) and [JSON feed]({abs_url(u('/feed.json'))})",
        f"- [Good AI]({abs_url(u('/good/'))}) and [Bad AI]({abs_url(u('/bad/'))}): every story is sorted by whether it "
        f"points toward a better or a worse AI future. All time: {outlook['total']['good_pct']}% good, "
        f"{outlook['total']['bad_pct']}% bad; last 30 days: {win['30d']['good_pct']}% good. "
        f"Raw numbers: {abs_url(u('/data/outlook.json'))}",
        *ctx.llms,
        "",
        "## Categories",
        "",
    ]
    for c in CATS:
        llms.append(f"- [{c['name']}]({abs_url(u('/category/' + c['slug'] + '/'))}): {c['description']}")
    llms += ["", "## Latest stories", ""]
    for s in stories[:60]:
        llms.append(f"- [{s['title']}]({abs_url(u(s['url']))}) ({s['day']}, {s['cat']['name']}): {plain(s['summary_text'], 200)}")
    write("/llms.txt", "\n".join(llms) + "\n")

    if SITE.get("indexnow_key"):
        write(f"/{SITE['indexnow_key']}.txt", SITE["indexnow_key"])

    # GitHub Pages: custom domain + no Jekyll processing.
    if not BASE_PATH:
        write("/CNAME", SITE["url"].split("://", 1)[1].rstrip("/") + "\n")
    write("/.nojekyll", "")

    n_files = sum(1 for _ in OUT.rglob("*") if _.is_file())
    print(json.dumps({"stories": len(stories), "predictions": len(predictions), "files": n_files,
                      "out": str(OUT), "base_path": BASE_PATH or "/"}))


if __name__ == "__main__":
    main()
