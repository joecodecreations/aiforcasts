"""Polite HTTP helpers shared by the deterministic pipeline (feeds, HN, enrich, scrapers).

stdlib only: urllib + threading. One user agent everywhere so publishers can identify us.
"""
from __future__ import annotations

import gzip
import random
import threading
import time
import urllib.error
import urllib.request
import zlib
from dataclasses import dataclass

USER_AGENT = "AIForcastsBot/1.0 (+https://aiforcasts.com/about/)"


@dataclass
class Response:
    url: str            # final URL after redirects
    status: int
    content_type: str
    body: bytes

    def text(self) -> str:
        charset = "utf-8"
        ct = self.content_type.lower()
        if "charset=" in ct:
            charset = ct.split("charset=", 1)[1].split(";")[0].strip().strip('"') or "utf-8"
        try:
            return self.body.decode(charset, errors="replace")
        except LookupError:
            return self.body.decode("utf-8", errors="replace")


class RateLimiter:
    """Minimum interval between calls, shared across threads (e.g. 3 req/s -> 0.34 s)."""

    def __init__(self, per_second: float):
        self.interval = 1.0 / per_second
        self.lock = threading.Lock()
        self.next_at = 0.0

    def wait(self) -> None:
        with self.lock:
            now = time.monotonic()
            delay = self.next_at - now
            self.next_at = max(now, self.next_at) + self.interval
        if delay > 0:
            time.sleep(delay)


def _decode(body: bytes, encoding: str) -> bytes:
    enc = (encoding or "").lower()
    # Some servers (deepmind.google) gzip without being asked; sniff the magic bytes too.
    if "gzip" in enc or body[:2] == b"\x1f\x8b":
        try:
            return gzip.decompress(body)
        except (OSError, EOFError):
            # Truncated by max_bytes: decompress what we have.
            try:
                return zlib.decompressobj(16 + zlib.MAX_WBITS).decompress(body)
            except zlib.error:
                return body
    if "deflate" in enc:
        try:
            return zlib.decompress(body)
        except zlib.error:
            try:
                return zlib.decompress(body, -zlib.MAX_WBITS)
            except zlib.error:
                return body
    return body


def fetch(url: str, *, timeout: float = 10.0, max_bytes: int = 1_500_000,
          accept: str = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
          retries: int = 0, backoff: float = 1.5, limiter: RateLimiter | None = None,
          only_types: tuple[str, ...] | None = None) -> Response:
    """GET a URL. Raises urllib.error.HTTPError / URLError / TimeoutError on failure.

    Retries (with exponential backoff + jitter) only on 429, 5xx and network errors.
    only_types: if the Content-Type doesn't start with one of these, the body is not read (b"").
    """
    attempt = 0
    while True:
        if limiter:
            limiter.wait()
        req = urllib.request.Request(url, headers={
            "User-Agent": USER_AGENT,
            "Accept": accept,
            "Accept-Encoding": "gzip, deflate",
            "Accept-Language": "en-US,en;q=0.8",
        })
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                ctype = (r.headers.get("Content-Type") or "").lower()
                if only_types and ctype and not any(ctype.startswith(t) for t in only_types):
                    return Response(r.geturl(), r.status, ctype, b"")
                raw = r.read(max_bytes)
                body = _decode(raw, r.headers.get("Content-Encoding", ""))
                return Response(r.geturl(), r.status, r.headers.get("Content-Type", ""), body)
        except urllib.error.HTTPError as e:
            retryable = e.code == 429 or 500 <= e.code < 600
            if not retryable or attempt >= retries:
                raise
            wait = backoff * (2 ** attempt)
            ra = e.headers.get("Retry-After") if e.headers else None
            if ra and ra.isdigit():
                wait = max(wait, min(60, int(ra)))
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError):
            if attempt >= retries:
                raise
            wait = backoff * (2 ** attempt)
        attempt += 1
        time.sleep(wait + random.uniform(0, 0.3))


class DomainGate:
    """Caps concurrent requests per domain (e.g. 2) while a thread pool runs wider."""

    def __init__(self, per_domain: int = 2):
        self.per_domain = per_domain
        self.lock = threading.Lock()
        self.sems: dict[str, threading.Semaphore] = {}

    def __call__(self, domain: str) -> threading.Semaphore:
        with self.lock:
            sem = self.sems.get(domain)
            if sem is None:
                sem = self.sems[domain] = threading.Semaphore(self.per_domain)
            return sem
