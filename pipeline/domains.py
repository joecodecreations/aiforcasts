"""Domain lists from config/domains.yaml + matching helpers (host suffix, optional path prefix)."""
from __future__ import annotations

from functools import lru_cache
from urllib.parse import urlsplit

from .common import load_yaml


def host_path(url: str) -> tuple[str, str]:
    p = urlsplit(url or "")
    host = p.netloc.lower().split("@")[-1].split(":")[0]
    if host.startswith("www."):
        host = host[4:]
    return host, (p.path or "/").lower()


def _match(host: str, path: str, pattern: str) -> bool:
    pat_host, _, pat_path = pattern.lower().partition("/")
    if not (host == pat_host or host.endswith("." + pat_host)):
        return False
    return not pat_path or path.startswith("/" + pat_path)


@lru_cache(maxsize=1)
def config() -> dict:
    return load_yaml("domains.yaml") or {}


def matches(url: str, list_name: str) -> bool:
    host, path = host_path(url)
    return any(_match(host, path, p) for p in config().get(list_name) or [])


def is_official(url: str) -> bool:
    return matches(url, "official")


def is_major(url: str) -> bool:
    return matches(url, "major")


def is_ai_domain(url: str) -> bool:
    return matches(url, "ai_domains")


def is_blocked(url: str) -> bool:
    return matches(url, "block")


def _lookup(url: str, mapping: dict) -> str | None:
    host, path = host_path(url)
    best, best_len = None, -1
    for pat, value in (mapping or {}).items():
        if _match(host, path, pat) and len(pat) > best_len:
            best, best_len = value, len(pat)
    return best


def category_hint(url: str) -> str | None:
    return _lookup(url, config().get("category_hints"))


def publisher_for(url: str) -> str:
    """Known display name for a domain, else the bare host."""
    name = _lookup(url, config().get("publishers"))
    if name:
        return name
    host, _ = host_path(url)
    return host


def source_rank(url: str, feed_weight: int = 0) -> int:
    """Primary-source preference: official lab (3) > major outlet / strong feed (2) > other (1)."""
    if is_official(url):
        return 3
    if is_major(url) or feed_weight >= 4:
        return 2
    return 1
