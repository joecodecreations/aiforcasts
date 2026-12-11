#!/usr/bin/env python3
"""Deterministic checks on the built site in _site/. Exits non-zero on any error.

Checks: every page has a <title>, meta description, canonical and exactly one <h1>;
JSON-LD parses; every internal link and asset resolves to a built file; feeds and
sitemaps are well-formed XML; every sitemap URL exists.
"""
from __future__ import annotations

import json
import os
import re
import sys
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
OUT = Path(os.environ["AIF_OUT"]).resolve() if os.environ.get("AIF_OUT") else ROOT / "_site"
BASE_PATH = os.environ.get("BASE_PATH", "").rstrip("/")


class PageParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.title = None
        self.h1 = 0
        self.links: list[str] = []
        self.meta_desc = None
        self.canonical = None
        self.jsonld: list[str] = []
        self._in = None
        self._buf = ""

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "title":
            self._in, self._buf = "title", ""
        elif tag == "h1":
            self.h1 += 1
        elif tag == "a" and a.get("href"):
            self.links.append(a["href"])
        elif tag in ("link",) and a.get("rel") == "canonical":
            self.canonical = a.get("href")
        elif tag == "link" and a.get("rel") in ("stylesheet", "icon") and a.get("href"):
            self.links.append(a["href"])
        elif tag == "script":
            if a.get("type") == "application/ld+json":
                self._in, self._buf = "ld", ""
            elif a.get("src"):
                self.links.append(a["src"])
        elif tag == "meta" and a.get("name") == "description":
            self.meta_desc = a.get("content")

    def handle_endtag(self, tag):
        if tag == "title" and self._in == "title":
            self.title = self._buf.strip()
            self._in = None
        elif tag == "script" and self._in == "ld":
            self.jsonld.append(self._buf)
            self._in = None

    def handle_data(self, data):
        if self._in:
            self._buf += data


def resolve(href: str) -> Path | None:
    """Map an internal href to the file it should hit, or None if external."""
    parts = urlsplit(href)
    if parts.scheme or href.startswith(("#", "mailto:", "//")):
        return None
    path = parts.path
    if not path:
        return None
    if BASE_PATH and path.startswith(BASE_PATH):
        path = path[len(BASE_PATH):] or "/"
    target = OUT / path.lstrip("/")
    if path.endswith("/"):
        target = target / "index.html"
    return target


def main() -> int:
    if not OUT.exists():
        print("no _site/ — run web/build.py first")
        return 1
    errors: list[str] = []
    pages = list(OUT.rglob("*.html"))
    for page in pages:
        rel = page.relative_to(OUT)
        p = PageParser()
        p.feed(page.read_text(encoding="utf-8"))
        if not p.title:
            errors.append(f"{rel}: missing <title>")
        if rel.name != "404.html":
            if p.h1 != 1:
                errors.append(f"{rel}: has {p.h1} <h1>")
            if not p.canonical:
                errors.append(f"{rel}: missing canonical")
            if p.meta_desc is None or (not p.meta_desc.strip() and "search" not in str(rel)):
                errors.append(f"{rel}: missing meta description")
        for block in p.jsonld:
            try:
                json.loads(block)
            except json.JSONDecodeError as e:
                errors.append(f"{rel}: bad JSON-LD ({e})")
        for href in set(p.links):
            target = resolve(href)
            if target is not None and not target.exists():
                errors.append(f"{rel}: broken link {href}")
    xml_files = [OUT / "feed.xml", OUT / "sitemap.xml", OUT / "news-sitemap.xml"] + list(OUT.glob("category/*/feed.xml"))
    for f in xml_files:
        try:
            ET.parse(f)
        except Exception as e:  # noqa: BLE001
            errors.append(f"{f.relative_to(OUT)}: bad XML ({e})")
    try:
        sm = ET.parse(OUT / "sitemap.xml")
        ns = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
        for loc in sm.findall(".//s:loc", ns):
            path = urlsplit(loc.text).path
            t = resolve(path)
            if t is not None and not t.exists():
                errors.append(f"sitemap: {loc.text} has no file")
    except Exception:  # noqa: BLE001
        pass
    json.loads((OUT / "feed.json").read_text(encoding="utf-8"))
    json.loads((OUT / "search-index.json").read_text(encoding="utf-8"))
    for e in errors[:60]:
        print("ERROR", e)
    print(json.dumps({"pages": len(pages), "errors": len(errors)}))
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
