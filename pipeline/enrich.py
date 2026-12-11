"""Article metadata enrichment: og:image / twitter:image, site name, description, publish time.

Reads at most 1.5 MB of each page (10 s timeout), 12 fetches at once but never more than 2 per
domain. Results are cached in data/cache/enrich.jsonl keyed by url_key (local / Actions cache
only, git-ignored). Only metadata is kept: never article body text.

python -m pipeline.enrich URL [URL...]      # show what we extract
python -m pipeline.enrich --fix-images      # drop generic/logo images from story files
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import re
import sys
import threading
from collections import defaultdict
from datetime import timedelta
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

from . import domains, net
from .common import DATA, iso, now_utc, parse_iso, url_key
from .items import clean_description, parse_dt, strip_html

CACHE_DIR = DATA / "cache"
CACHE = CACHE_DIR / "enrich.jsonl"
RETRY_ERRORS_AFTER = timedelta(days=3)
GENERIC_IMAGE_MIN_USES = 3

_LOGO_RE = re.compile(
    r"(logo|favicon|sprite|placeholder|default[-_]?(?:og|share|social|image|img|thumb|card)|"
    r"og[-_]default|blank\.(?:gif|png)|spacer|/pixel|1x1|transparent\.(?:gif|png)|apple-touch-icon|"
    r"site[-_]?icon|gravatar|/avatars?/|brand[-_]?mark|social[-_]?share[-_]?default)", re.I)
_SKIP_EXT = (".svg", ".ico", ".svgz")
_NO_FETCH_EXT = (".pdf", ".zip", ".gz", ".tar", ".mp4", ".mp3", ".mov", ".png", ".jpg", ".jpeg", ".gif", ".webp")
_BOILERPLATE_DESC = re.compile(
    r"^Contribute to .* by creating an account on GitHub|^Sign in to |^Enable JavaScript|^Please enable|"
    r"^Something went wrong|^Just a moment|^Access denied|^Attention Required|^We've detected unusual", re.I)
_JSONLD_DATE = re.compile(r'"datePublished"\s*:\s*"([^"]{8,40})"')
_JSONLD_IMAGE = re.compile(r'"image"\s*:\s*(?:\[\s*)?(?:\{[^{}]*?"url"\s*:\s*)?"(https?:[^"\s]+)"')


class _MetaParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.meta: dict[str, str] = {}
        self.title = ""
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs if k}
        if tag == "meta":
            key = (a.get("property") or a.get("name") or a.get("itemprop") or "").strip().lower()
            content = a.get("content", "").strip()
            if key and content and key not in self.meta:
                self.meta[key] = content
        elif tag == "title" and not self.title:
            self._in_title = True

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title:
            self.title += data


def _head(html_text: str) -> str:
    m = re.search(r"</head\s*>", html_text, re.I)
    return html_text[: m.start()] if m else html_text[:600_000]


def _abs_image(raw: str, base: str) -> str | None:
    raw = (raw or "").strip()
    if not raw or raw.startswith(("data:", "blob:")):
        return None
    u = urljoin(base, raw)
    if u.startswith("//"):
        u = "https:" + u
    if u.startswith("http://"):
        u = "https://" + u[7:]
    if not u.startswith("https://"):
        return None
    path = urlsplit(u).path.lower()
    if path.endswith(_SKIP_EXT) or _LOGO_RE.search(u):
        return None
    return u


def _int(v) -> int | None:
    try:
        return int(float(str(v).strip()))
    except (TypeError, ValueError):
        return None


def extract(html_text: str, final_url: str) -> dict:
    """Pure function: page HTML -> metadata dict (testable without the network)."""
    head = _head(html_text)
    p = _MetaParser()
    try:
        p.feed(head)
    except Exception:  # noqa: BLE001 - malformed markup: keep what we got
        pass
    m = p.meta
    image = None
    for key in ("og:image:secure_url", "og:image", "og:image:url", "twitter:image", "twitter:image:src"):
        if m.get(key):
            w, h = _int(m.get("og:image:width")), _int(m.get("og:image:height"))
            if (w and w < 200) or (h and h < 100):
                break
            image = _abs_image(m[key], final_url)
            if image:
                break
    if not image:
        jm = _JSONLD_IMAGE.search(html_text[:800_000])
        if jm:
            image = _abs_image(jm.group(1).replace("\\/", "/"), final_url)
    published = None
    for key in ("article:published_time", "og:article:published_time", "datepublished", "date",
                "pubdate", "publish-date", "parsely-pub-date", "sailthru.date", "dc.date", "dc.date.issued",
                "citation_publication_date", "citation_date"):
        if m.get(key):
            dt = parse_dt(m[key])
            if dt:
                published = iso(dt)
                break
    if not published:
        jd = _JSONLD_DATE.search(html_text[:800_000])
        if jd:
            dt = parse_dt(jd.group(1))
            published = iso(dt) if dt else None
    desc = m.get("og:description") or m.get("description") or m.get("twitter:description") or ""
    if _BOILERPLATE_DESC.search(desc):
        desc = ""
    alt = m.get("og:image:alt") or m.get("twitter:image:alt") or ""
    if _BOILERPLATE_DESC.search(alt):
        alt = ""
    return {
        "image": image,
        "image_alt": strip_html(alt)[:200],
        "site_name": strip_html(m.get("og:site_name") or m.get("application-name") or "")[:80],
        "description": clean_description(desc),
        "published": published,
        "og_title": strip_html(m.get("og:title") or m.get("twitter:title") or p.title or "")[:300],
    }


# ---------------------------------------------------------------- cache

_lock = threading.Lock()
_cache: dict[str, dict] | None = None


def load_cache() -> dict[str, dict]:
    global _cache
    if _cache is None:
        _cache = {}
        if CACHE.exists():
            with open(CACHE, encoding="utf-8") as f:
                for line in f:
                    try:
                        e = json.loads(line)
                        _cache[e["key"]] = e
                    except (json.JSONDecodeError, KeyError):
                        continue
    return _cache


def _append(entry: dict) -> None:
    with _lock:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        with open(CACHE, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        load_cache()[entry["key"]] = entry


def compact_cache(max_age_days: int = 180) -> int:
    """Rewrite the jsonl with one line per key (last wins), dropping entries older than max_age_days."""
    cache = load_cache()
    cutoff = now_utc() - timedelta(days=max_age_days)
    for k in [k for k, e in cache.items() if _older_than(e, cutoff)]:
        del cache[k]
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = CACHE.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        for e in cache.values():
            f.write(json.dumps(e, ensure_ascii=False) + "\n")
    tmp.replace(CACHE)
    return len(cache)


def _older_than(entry: dict, cutoff) -> bool:
    try:
        return parse_iso(entry["fetched"]) < cutoff
    except (KeyError, ValueError):
        return False


def _fresh(entry: dict | None) -> bool:
    if not entry:
        return False
    if not entry.get("error"):
        return True
    try:
        return now_utc() - parse_iso(entry["fetched"]) < RETRY_ERRORS_AFTER
    except (KeyError, ValueError):
        return False


def fetch_one(url: str, gate: net.DomainGate | None = None) -> dict:
    entry = {"key": url_key(url), "url": url, "final_url": url, "status": None, "error": None,
             "fetched": iso(now_utc()), "image": None, "image_alt": "", "site_name": "",
             "description": "", "published": None, "og_title": ""}
    path = urlsplit(url).path.lower()
    if path.endswith(_NO_FETCH_EXT):
        entry["error"] = "skipped: not html"
        return entry
    sem = gate(domains.host_path(url)[0]) if gate else None
    try:
        if sem:
            sem.acquire()
        resp = net.fetch(url, timeout=10, max_bytes=1_500_000,
                         only_types=("text/html", "application/xhtml", "text/plain"))
        entry["status"], entry["final_url"] = resp.status, resp.url
        if resp.body:
            entry.update(extract(resp.text(), resp.url))
        else:
            entry["error"] = "not html"
    except Exception as e:  # noqa: BLE001
        code = getattr(e, "code", None)
        entry["status"] = code
        entry["error"] = f"{type(e).__name__}: {str(e)[:120]}"
    finally:
        if sem:
            sem.release()
    return entry


def _interleave(urls: list[str]) -> list[str]:
    """Round-robin by domain so one busy domain doesn't tie up the worker pool."""
    buckets: dict[str, list[str]] = defaultdict(list)
    for u in urls:
        buckets[domains.host_path(u)[0]].append(u)
    out, lists = [], list(buckets.values())
    i = 0
    while any(lists):
        for lst in lists:
            if i < len(lst):
                out.append(lst[i])
        i += 1
        if all(i >= len(lst) for lst in lists):
            break
    return out


def enrich_many(urls, workers: int = 12, per_domain: int = 2, refresh: bool = False,
                progress=None) -> dict[str, dict]:
    """url_key -> cache entry for every URL (fetching the ones not cached)."""
    cache = load_cache()
    want = list(dict.fromkeys(u for u in urls if u))
    todo = [u for u in want if refresh or not _fresh(cache.get(url_key(u)))]
    gate = net.DomainGate(per_domain)
    done = 0
    if todo:
        with cf.ThreadPoolExecutor(workers) as ex:
            for entry in ex.map(lambda u: fetch_one(u, gate), _interleave(todo)):
                _append(entry)
                done += 1
                if progress and done % 50 == 0:
                    progress(done, len(todo))
    return {url_key(u): cache.get(url_key(u)) for u in want}


# ---------------------------------------------------------------- generic image detection

def generic_images(min_uses: int = GENERIC_IMAGE_MIN_USES) -> set[str]:
    """Images used by >= min_uses different articles (site-wide default share cards / logos)."""
    uses: dict[str, set] = defaultdict(set)
    for e in load_cache().values():
        if e.get("image"):
            uses[e["image"]].add(e["key"])
    return {img for img, keys in uses.items() if len(keys) >= min_uses}


def image_for(entry: dict | None, publisher: str, generic: set[str] | None = None,
              fallback: str | None = None, alt: str = "") -> dict | None:
    """Story image dict {url, alt, credit} or None."""
    url = (entry or {}).get("image")
    if url and generic and url in generic:
        url = None
    if not url and fallback:
        url = _abs_image(fallback, (entry or {}).get("final_url") or fallback)
        if url and generic and url in generic:
            url = None
    if not url:
        return None
    return {"url": url, "alt": ((entry or {}).get("image_alt") or alt or "")[:200], "credit": publisher}


def publisher_from(entry: dict | None, url: str) -> str:
    """Curated domain map first (consistent names), then og:site_name, then the host."""
    known = domains.publisher_for(url)
    host = domains.host_path(url)[0]
    if known and known != host:
        return known
    site = ((entry or {}).get("site_name") or "").strip()
    if site and len(site) <= 60 and not site.startswith(("http", "@")):
        return site
    return known or host


def fix_story_images() -> int:
    """Null out images that turned out to be generic (shared by many articles)."""
    from .common import load_stories
    from .stories import update_file
    generic = generic_images()

    def drop(s: dict) -> bool:
        if (s.get("image") or {}).get("url") in generic:
            s["image"] = None
            return True
        return False

    return sum(update_file(s["_path"], drop) for s in load_stories()
               if (s.get("image") or {}).get("url") in generic)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("urls", nargs="*")
    ap.add_argument("--refresh", action="store_true")
    ap.add_argument("--fix-images", action="store_true")
    ap.add_argument("--compact", action="store_true")
    args = ap.parse_args(argv)
    if args.fix_images:
        print(json.dumps({"images_removed": fix_story_images()}))
    if args.compact:
        print(json.dumps({"cache_entries": compact_cache()}))
    if args.urls:
        res = enrich_many(args.urls, refresh=args.refresh)
        for u in args.urls:
            print(json.dumps(res[url_key(u)], indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
