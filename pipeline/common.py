"""Shared helpers: paths, config, URL canonicalization, slugs and story file I/O.

Story files are the single source of truth for the site. One JSON file per story at
data/stories/YYYY/MM/YYYY-MM-DD-<slug>.json. Every stage of the pipeline reads and
writes them through load_stories() / write_story() so the format stays in one place.
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config"
DATA = ROOT / "data"
STORIES = DATA / "stories"
DIGESTS = DATA / "digests"
CONTENT = ROOT / "content"

# Story schema (keys in write order). Anything else in a story dict is dropped on write.
STORY_KEYS = [
    "id", "slug", "title", "date", "category", "tags", "summary", "key_points",
    "why_it_matters", "outlook", "sources", "image", "signals", "importance", "origin", "ai",
    "updated",
]
# outlook (optional until the AI layer fills it): {"side": "good"|"bad", "score": -100..100,
#   "why": "<= 20 words", "by": "ai"|"rules"}. Positive score = toward a good/utopian AI future,
#   negative = toward a bad/dystopian one. The site computes a rules-based outlook at build time
#   for stories that don't have one (pipeline/outlook.py).

TRACKING_PARAMS = re.compile(
    r"^(utm_.*|ref|ref_src|ref_url|fbclid|gclid|mc_cid|mc_eid|igshid|si|cmpid|"
    r"src|source|feature|guccounter|guce_.*|_hsenc|_hsmi|mkt_tok|ncid|sr_share|smid|"
    r"taid|ito|cid|s_cid|campaign|via|share|output)$",
    re.I,
)


def load_yaml(name: str):
    with open(CONFIG / name, encoding="utf-8") as f:
        return yaml.safe_load(f)


def site_config() -> dict:
    return load_yaml("site.yaml")


def categories() -> list[dict]:
    return load_yaml("categories.yaml")


def category_slugs() -> list[str]:
    return [c["slug"] for c in categories()]


def now_utc() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc)


def canonical_url(url: str) -> str:
    """Normalize a URL so the same article from two feeds dedupes to one key."""
    url = (url or "").strip()
    if not url:
        return ""
    parts = urlsplit(url)
    scheme = "https" if parts.scheme in ("http", "https", "") else parts.scheme
    host = parts.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    if host.startswith("m.") and host.count(".") >= 2:
        host = host[2:]
    path = re.sub(r"/{2,}", "/", parts.path or "/")
    if path != "/" and path.endswith("/"):
        path = path[:-1]
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=False)
             if not TRACKING_PARAMS.match(k)]
    # arXiv: abs/pdf/html variants and versions are the same paper.
    if host == "arxiv.org":
        m = re.match(r"^/(abs|pdf|html)/([0-9]{4}\.[0-9]{4,5})(v[0-9]+)?(\.pdf)?$", path)
        if m:
            path = f"/abs/{m.group(2)}"
    # YouTube: keep only v=.
    if host in ("youtube.com", "youtu.be"):
        if host == "youtu.be":
            return f"https://youtube.com/watch?v={path.strip('/')}"
        query = [(k, v) for k, v in query if k == "v"]
    return urlunsplit((scheme, host, path, urlencode(sorted(query)), ""))


def url_key(url: str) -> str:
    return hashlib.sha1(canonical_url(url).encode()).hexdigest()[:12]


def domain_of(url: str) -> str:
    host = urlsplit(url).netloc.lower()
    return host[4:] if host.startswith("www.") else host


def slugify(text: str, max_len: int = 72) -> str:
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    text = re.sub(r"[^a-zA-Z0-9]+", "-", text.lower()).strip("-")
    if len(text) > max_len:
        text = text[:max_len].rsplit("-", 1)[0]
    return text or "story"


STOPWORDS = set(
    "a an the and or of to in on for with by from at as is are was were be been it its "
    "this that these those new how why what who will can could would should into over "
    "after about than vs via up out not no now just more most has have had your our their "
    "says said report reports".split()
)


def title_tokens(title: str) -> set[str]:
    words = re.findall(r"[a-z0-9][a-z0-9\.\-]*", (title or "").lower())
    return {w.strip(".-") for w in words if w not in STOPWORDS and len(w) > 1}


def title_similarity(a: str, b: str) -> float:
    ta, tb = title_tokens(a), title_tokens(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


# ---------------------------------------------------------------- story I/O


def story_path(story: dict) -> Path:
    d = parse_iso(story["date"])
    return STORIES / f"{d:%Y}" / f"{d:%m}" / f"{d:%Y-%m-%d}-{story['slug']}.json"


def story_url(story: dict) -> str:
    d = parse_iso(story["date"])
    return f"/news/{d:%Y}/{d:%m}/{d:%d}/{story['slug']}/"


def write_story(story: dict) -> Path:
    clean = {k: story.get(k) for k in STORY_KEYS}
    path = story_path(clean)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(clean, ensure_ascii=False, indent=2) + "\n"
    if not path.exists() or path.read_text(encoding="utf-8") != text:
        path.write_text(text, encoding="utf-8")
    return path


def load_stories() -> list[dict]:
    out = []
    for p in sorted(STORIES.rglob("*.json")):
        try:
            s = json.loads(p.read_text(encoding="utf-8"))
        except json.JSONDecodeError as e:
            raise SystemExit(f"Bad story JSON {p}: {e}")
        s["_path"] = str(p.relative_to(ROOT))
        out.append(s)
    out.sort(key=lambda s: (s["date"], s["id"]), reverse=True)
    return out


def unique_slug(base: str, date: str, taken: set[str]) -> str:
    """Slugs only need to be unique per day (they live under /news/YYYY/MM/DD/)."""
    day = date[:10]
    slug = base
    n = 2
    while f"{day}/{slug}" in taken:
        slug = f"{base}-{n}"
        n += 1
    taken.add(f"{day}/{slug}")
    return slug
