"""AI layer: one interface over several text providers, plus the deterministic text guards.

The AI only writes text and picks from fixed enums. Everything it returns is checked in code
(the guards at the bottom of this file, used by pipeline/summarize.py and pipeline/digest.py),
and every caller has a deterministic fallback, so the site still builds when every provider
is down.

Providers, chosen with --provider or env AIF_AI_PROVIDERS (comma-separated; the first one
that answers wins, per batch):

  anthropic   Claude API, Claude Haiku 5.5. Only when ANTHROPIC_API_KEY is set.
  cli:claude  `claude -p` (Claude Code CLI). Uses the signed-in subscription, or
              CLAUDE_CODE_OAUTH_TOKEN from `claude setup-token` (works in GitHub Actions).
  cli:agy     `agy -p` (Antigravity CLI: Gemini on Joey's Google AI Ultra plan, $0). Model
              gemini-4-neon-low unless AIF_AGY_MODEL is set.
  cli:grok    `grok -p` (Grok CLI signed in with grok.com, $0 on the subscription).
  none        no AI: callers use their deterministic fallback.
  github      GitHub Models. GitHub retired the service on 2026-07-30, so this name is
              accepted (old configs keep working) but always reports "unavailable".

Usage:  python -m pipeline.ai --check            # which providers are usable here
        python -m pipeline.ai --check --ping     # plus a tiny live call to each
"""
from __future__ import annotations

import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from datetime import datetime, timezone

DEFAULT_PROVIDERS = "anthropic,cli:claude,none"
CLI_TIMEOUT = int(os.environ.get("AIF_CLI_TIMEOUT", "300"))


class AIError(Exception):
    """A provider could not produce usable JSON. `quota` marks rate/usage-limit failures."""

    def __init__(self, msg: str, quota: bool = False):
        super().__init__(msg)
        self.quota = quota


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------- rate limiting


class RateLimiter:
    """Token bucket: at most `per_minute` calls in any 60 s window and `per_day` per 24 h.

    acquire() blocks until a slot is free; a full day budget raises AIError(quota=True).
    """

    def __init__(self, per_minute: float | None = None, per_day: int | None = None):
        self.per_minute = per_minute
        self.per_day = per_day
        self.minute: deque[float] = deque()
        self.day: deque[float] = deque()
        self.lock = threading.Lock()

    def acquire(self) -> None:
        while True:
            with self.lock:
                t = time.monotonic()
                while self.minute and t - self.minute[0] >= 60:
                    self.minute.popleft()
                while self.day and t - self.day[0] >= 86400:
                    self.day.popleft()
                if self.per_day and len(self.day) >= self.per_day:
                    raise AIError(f"daily request cap ({self.per_day}) reached", quota=True)
                if not self.per_minute or len(self.minute) < self.per_minute:
                    self.minute.append(t)
                    self.day.append(t)
                    return
                wait = 60 - (t - self.minute[0]) + 0.05
            time.sleep(max(wait, 0.05))


# ---------------------------------------------------------------- JSON extraction


def extract_json(text: str) -> dict:
    """Parse the first JSON object in a model reply (tolerates ```json fences and chatter)."""
    if not isinstance(text, str) or not text.strip():
        raise AIError("empty reply")
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*", "", t)
    t = re.sub(r"\s*```$", "", t)
    try:
        obj = json.loads(t)
    except json.JSONDecodeError:
        i = t.find("{")
        if i < 0:
            raise AIError(f"no JSON object in reply: {t[:120]!r}")
        try:
            obj, _ = json.JSONDecoder().raw_decode(t[i:])
        except json.JSONDecodeError as e:
            raise AIError(f"bad JSON in reply: {e}")
    if not isinstance(obj, dict):
        raise AIError("reply JSON is not an object")
    return obj


# ---------------------------------------------------------------- providers


class Provider:
    name = "base"
    model = ""

    def __init__(self):
        self.limiter = RateLimiter()
        self.fail_streak = 0
        self.dead_until = 0.0
        self.lock = threading.Lock()

    def available(self) -> tuple[bool, str]:
        return False, "not implemented"

    def complete_json(self, system: str, user: str, schema_hint: dict | None = None) -> dict:
        raise NotImplementedError

    # Circuit breaker: 3 failures in a row parks the provider for 10 min (30 min on quota).
    def usable(self) -> bool:
        return time.monotonic() >= self.dead_until

    def record(self, ok: bool, err: AIError | None = None) -> None:
        with self.lock:
            if ok:
                self.fail_streak = 0
                return
            self.fail_streak += 1
            if (err is not None and err.quota) or self.fail_streak >= 3:
                self.dead_until = time.monotonic() + (1800 if err is not None and err.quota else 600)
                self.fail_streak = 0

    def info(self) -> dict:
        return {"provider": self.name, "model": self.model}


class GitHubModelsProvider(Provider):
    name = "github"
    model = "retired"

    def available(self):
        return False, "GitHub Models was retired by GitHub on 2026-07-30 (inference API gone)"


class AnthropicProvider(Provider):
    """Claude API via the official SDK. Haiku 5.5 is the cheapest current model ($0.10/$0.50 per MTok)."""

    name = "anthropic"

    def __init__(self):
        super().__init__()
        self.model = os.environ.get("AIF_ANTHROPIC_MODEL", "claude-haiku-5-5")
        self.effort = os.environ.get("AIF_ANTHROPIC_EFFORT", "low")
        self.limiter = RateLimiter(per_minute=float(os.environ.get("AIF_ANTHROPIC_RPM", "50")))
        self._client = None

    def available(self):
        if not os.environ.get("ANTHROPIC_API_KEY"):
            return False, "ANTHROPIC_API_KEY is not set"
        try:
            import anthropic  # noqa: F401
        except ImportError:
            return False, "python package 'anthropic' is not installed"
        return True, f"model {self.model}"

    def client(self):
        with self.lock:
            if self._client is None:
                import anthropic

                self._client = anthropic.Anthropic(max_retries=4, timeout=180.0)
            return self._client

    def complete_json(self, system, user, schema_hint=None):
        import anthropic

        self.limiter.acquire()
        output_config: dict = {"effort": self.effort}
        if schema_hint:
            output_config["format"] = {"type": "json_schema", "schema": schema_hint}
        try:
            resp = self.client().messages.create(
                model=self.model,
                max_tokens=16000,
                system=system,
                messages=[{"role": "user", "content": user}],
                output_config=output_config,
            )
        except anthropic.RateLimitError as e:
            raise AIError(f"anthropic rate limited: {e}", quota=True)
        except anthropic.APIStatusError as e:
            raise AIError(f"anthropic HTTP {e.status_code}: {e.message}",
                          quota=e.status_code in (402, 529))
        except anthropic.APIConnectionError as e:
            raise AIError(f"anthropic connection error: {e}")
        if resp.stop_reason == "refusal":
            raise AIError("anthropic refused the request")
        if resp.stop_reason == "max_tokens":
            raise AIError("anthropic reply truncated at max_tokens")
        text = "".join(b.text for b in resp.content if b.type == "text")
        return extract_json(text)


def _clean_env_for_claude() -> dict:
    """Strip the variables a parent Claude Code session sets, so `claude -p` uses its own login."""
    env = dict(os.environ)
    if env.get("CLAUDECODE") or env.get("CLAUDE_CODE_ENTRYPOINT"):
        for k in list(env):
            if (k.startswith(("CLAUDE", "ANTHROPIC_BASE_URL"))
                    and k not in ("CLAUDE_CODE_OAUTH_TOKEN",)):
                env.pop(k, None)
    return env


class CLIProvider(Provider):
    """Shell out to a local agent CLI in print mode. Each call runs in an empty temp folder."""

    BINARIES = {"claude": "claude", "agy": "agy", "grok": "grok"}
    # agy's menu-bar default ran ~7x slower (216 s vs 32 s per 5-story batch) with no better text.
    DEFAULT_MODELS = {"claude": "haiku", "agy": "gemini-4-neon-low", "grok": ""}

    def __init__(self, tool: str):
        super().__init__()
        if tool not in self.BINARIES:
            raise ValueError(f"unknown CLI provider cli:{tool} (use one of {', '.join(self.BINARIES)})")
        self.tool = tool
        self.name = f"cli:{tool}"
        # Pinned defaults keep output stable and fast; set AIF_<TOOL>_MODEL="" to use the CLI's own
        # default (for agy that is whatever model is picked in the Gemini menu-bar app).
        self.model = os.environ.get(f"AIF_{tool.upper()}_MODEL", self.DEFAULT_MODELS.get(tool, ""))
        rpm = os.environ.get(f"AIF_{tool.upper()}_RPM")
        self.limiter = RateLimiter(per_minute=float(rpm) if rpm else None)

    def available(self):
        path = shutil.which(self.BINARIES[self.tool])
        if not path:
            return False, f"`{self.BINARIES[self.tool]}` not on PATH"
        if self.tool == "claude" and not os.environ.get("CLAUDE_CODE_OAUTH_TOKEN") \
                and not os.environ.get("ANTHROPIC_API_KEY"):
            try:
                out = subprocess.run([path, "auth", "status"], capture_output=True, text=True,
                                     timeout=30, env=_clean_env_for_claude())
                if '"loggedIn": false' in out.stdout:
                    return False, "claude CLI is not signed in (run `claude auth login`, " \
                                  "or set CLAUDE_CODE_OAUTH_TOKEN from `claude setup-token`)"
            except (OSError, subprocess.SubprocessError):
                pass
        return True, path + (f" (model {self.model})" if self.model else " (default model)")

    def info(self):
        return {"provider": self.name, "model": self.model or "default"}

    def _command(self, system: str, user: str, schema: str | None) -> tuple[list[str], str | None]:
        tool_note = ("Answer directly from the input in this message. Do not use tools, do not "
                     "browse, do not read or create files.\n\n")
        combined = f"{system}\n\n---\n\n{tool_note}{user}"
        if self.tool == "claude":
            cmd = ["claude", "-p", "--tools", "", "--setting-sources", "", "--strict-mcp-config",
                   "--no-session-persistence", "--output-format", "json",
                   "--system-prompt", system]
            if self.model:
                cmd += ["--model", self.model]
            if schema:
                cmd += ["--json-schema", schema]
            return cmd, tool_note + user  # prompt on stdin
        if self.tool == "agy":
            cmd = ["agy", "-p", combined, "--output-format", "json", "--sandbox",
                   "--disable-slash-commands", "--print-timeout", f"{CLI_TIMEOUT - 10}s"]
            if self.model:
                cmd += ["--model", self.model]
            if schema:
                cmd += ["--json-schema", schema]
            return cmd, None
        # grok
        cmd = ["grok", "-p", combined, "--output-format", "json", "--no-memory", "--no-subagents",
               "--disable-web-search", "--tools", ""]
        if self.model:
            cmd += ["-m", self.model]
        if schema:
            cmd += ["--json-schema", schema]
        return cmd, None

    def complete_json(self, system, user, schema_hint=None):
        self.limiter.acquire()
        schema = json.dumps(schema_hint, separators=(",", ":")) if schema_hint else None
        cmd, stdin = self._command(system, user, schema)
        env = _clean_env_for_claude() if self.tool == "claude" else dict(os.environ)
        workdir = tempfile.mkdtemp(prefix="aif-ai-")
        try:
            proc = subprocess.run(cmd, input=stdin, capture_output=True, text=True,
                                  timeout=CLI_TIMEOUT, cwd=workdir, env=env)
        except subprocess.TimeoutExpired:
            raise AIError(f"{self.name} timed out after {CLI_TIMEOUT}s")
        except OSError as e:
            raise AIError(f"{self.name} could not start: {e}")
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
        return self._parse(proc)

    def _parse(self, proc: subprocess.CompletedProcess) -> dict:
        out = (proc.stdout or "").strip()
        i = out.find("{")
        if i < 0:
            msg = (proc.stderr or out or f"exit {proc.returncode}").strip()[-300:]
            raise AIError(f"{self.name} failed: {msg}", quota=_looks_like_quota(msg))
        try:
            data, _ = json.JSONDecoder().raw_decode(out[i:])
        except json.JSONDecodeError:
            raise AIError(f"{self.name} printed non-JSON: {out[:200]!r}")
        if self.tool == "agy":
            bad = data.get("status") not in (None, "SUCCESS")
            text = data.get("response")
        else:
            bad = bool(data.get("is_error"))
            text = data.get("result") if data.get("result") is not None else data.get("text")
        if bad:
            msg = str(text or data.get("status") or data)[:300]
            raise AIError(f"{self.name} error: {msg}", quota=_looks_like_quota(msg))
        so = data.get("structured_output")
        if isinstance(so, dict):
            return so
        return extract_json(text or "")


def _looks_like_quota(msg: str) -> bool:
    return bool(re.search(r"quota|rate.?limit|usage limit|too many requests|\b429\b|exhausted",
                          msg or "", re.I))


class NoneProvider(Provider):
    name = "none"
    model = ""

    def available(self):
        return True, "deterministic fallback (no AI)"


def make_provider(spec: str) -> Provider:
    spec = spec.strip()
    if spec == "anthropic":
        return AnthropicProvider()
    if spec == "github":
        return GitHubModelsProvider()
    if spec == "none":
        return NoneProvider()
    if spec.startswith("cli:"):
        return CLIProvider(spec[4:])
    if spec in CLIProvider.BINARIES:  # allow bare "agy", "grok", "claude"
        return CLIProvider(spec)
    raise ValueError(f"unknown AI provider {spec!r}")


class Chain:
    """Ordered providers. complete_json() tries them in order and returns (json, provider).

    `start` rotates the order so parallel workers can spread batches over several
    providers (summarize --spread). `none` never answers: it only marks that the caller
    may fall back to its deterministic output.
    """

    def __init__(self, spec: str | None = None, quiet: bool = False):
        spec = spec or os.environ.get("AIF_AI_PROVIDERS") or DEFAULT_PROVIDERS
        self.providers: list[Provider] = []
        self.skipped: list[tuple[str, str]] = []
        for part in [p for p in spec.split(",") if p.strip()]:
            p = make_provider(part)
            ok, why = p.available()
            if ok and not isinstance(p, NoneProvider):
                self.providers.append(p)
            elif not ok:
                self.skipped.append((p.name, why))
        if not quiet:
            for name, why in self.skipped:
                print(f"[ai] skipping {name}: {why}", file=sys.stderr)
            names = ", ".join(p.name for p in self.providers) or "none (deterministic fallback only)"
            print(f"[ai] providers: {names}", file=sys.stderr)

    @property
    def has_ai(self) -> bool:
        return bool(self.providers)

    def complete_json(self, system: str, user: str, schema_hint: dict | None = None,
                      start: int = 0) -> tuple[dict, Provider]:
        if not self.providers:
            raise AIError("no AI provider available")
        n = len(self.providers)
        order = [self.providers[(start + k) % n] for k in range(n)]
        errors = []
        for p in order:
            if not p.usable():
                errors.append(f"{p.name}: parked after repeated failures")
                continue
            try:
                out = p.complete_json(system, user, schema_hint)
            except AIError as e:
                p.record(False, e)
                errors.append(f"{p.name}: {e}")
                continue
            p.record(True)
            return out, p
        raise AIError("; ".join(errors) or "all providers failed")


# ---------------------------------------------------------------- text guards
# Deterministic checks shared by summaries and digests. Each returns a reason string or None.

HYPE_WORDS = [
    "revolutionary", "revolutionize", "revolutionizes", "game-changer", "game changer",
    "game-changing", "groundbreaking", "ground-breaking", "unprecedented", "mind-blowing",
    "jaw-dropping", "stunning", "massive", "huge", "exciting", "paradigm shift",
    "the future of", "in a world where", "buckle up", "whirlwind", "seismic", "earth-shattering",
]
_HYPE_RE = re.compile(r"\b(" + "|".join(re.escape(w) for w in HYPE_WORDS) + r")\b", re.I)
_FIRST_PERSON_RE = re.compile(r"(?<![.\w/@-])(I|I'm|I've|we|We|we're|We're|our|Our|ours|us|me|my|My)\b(?![.\w/-])")
_QUOTED_RE = re.compile(r"\"[^\"]*\"|“[^”]*”")
_URL_RE = re.compile(r"https?://|\bwww\.|\b[a-z0-9-]+\.(?:com|org|net|io|ai|co|dev|gov|edu)/", re.I)
_MD_RE = re.compile(r"\*\*[^*\s][^*]*\*\*|\b__[^_\s][^_]*__\b|`|^\s*#{1,6}\s|\[[^\]]+\]\([^)]*\)|^\s*[-*•]\s|"
                    r"<[a-z/][^>]*>",
                    re.M | re.I)
_CLICKBAIT_RE = re.compile(
    r"you won'?t believe|here'?s why|this is why|what you need to know|everything you need|"
    r"the truth about|will blow your mind|shocking|jaw-dropping|\bsecret\b|must[- ]see", re.I)
_META_RE = re.compile(r"\b(the|this) (input|metadata|provided description|feed (?:description|entry|item))\b|"
                      r"\bno (further|additional|other) (details|information)\b|"
                      r"\bdid not (include|provide|give) (any )?(further|additional|more) (details|information)\b",
                      re.I)
_ABBREV = {"inc", "corp", "co", "ltd", "llc", "vs", "etc", "e.g", "i.e", "dr", "mr", "mrs", "ms",
           "st", "no", "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep", "sept", "oct",
           "nov", "dec", "approx", "est", "fig", "jr", "sr", "gov", "sen", "rep", "u.s", "u.k",
           "e.u", "u.n"}

WORD_RE = re.compile(r"[a-z0-9]+(?:['’][a-z]+)?")


def norm_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def word_count(text: str) -> int:
    return len((text or "").split())


def words(text: str) -> list[str]:
    return WORD_RE.findall((text or "").lower().replace("’", "'"))


def sentences(text: str) -> list[str]:
    """Split prose into sentences, keeping abbreviations (U.S., Inc., e.g.) and decimals intact."""
    text = norm_ws(text)
    if not text:
        return []
    parts = re.split(r"(?<=[.!?])[\"”’)]?\s+(?=[A-Z0-9\"“‘($])", text)
    out: list[str] = []
    for part in parts:
        if out:
            prev = out[-1]
            last = prev.rstrip(".").split(" ")[-1].lower().strip("(\"“")
            if last in _ABBREV or re.search(r"(?:^|\s)(?:[A-Z]\.){1,3}$", prev):
                out[-1] = prev + " " + part
                continue
        out.append(part)
    return out


def ngram_set(tokens: list[str], n: int) -> set[tuple[str, ...]]:
    return {tuple(tokens[i:i + n]) for i in range(len(tokens) - n + 1)}


def copied_run(candidate: str, sources: list[str], n: int = 9) -> str | None:
    """The first run of n consecutive words that `candidate` shares with any source, or None."""
    cand = words(candidate)
    if len(cand) < n:
        return None
    grams = set()
    for s in sources:
        grams |= ngram_set(words(s), n)
    if not grams:
        return None
    for i in range(len(cand) - n + 1):
        g = tuple(cand[i:i + n])
        if g in grams:
            return " ".join(g)
    return None


def has_url(text: str) -> bool:
    return bool(_URL_RE.search(text or ""))


def has_markdown(text: str) -> bool:
    return bool(_MD_RE.search(text or ""))


def hype_word(text: str) -> str | None:
    m = _HYPE_RE.search(text or "")
    return m.group(1) if m else None


def first_person(text: str, titles: list[str] | None = None) -> str | None:
    """First-person words outside quotes, outside headlines it cites (a post titled "I Don't
    Like LLMs") and not a Roman numeral (World War I, Phase I)."""
    t = _QUOTED_RE.sub(" ", text or "")
    for title in titles or []:
        if title and len(title) >= 8:
            t = re.sub(re.escape(title), " ", t, flags=re.I)
    t = re.sub(r"\b(War|Phase|Part|Type|Class|Chapter|Title|Stage|Tier|Level|Grade|Season) I\b", " ", t)
    m = _FIRST_PERSON_RE.search(t)
    return m.group(1) if m else None


def is_clickbait(title: str) -> bool:
    return bool(_CLICKBAIT_RE.search(title or ""))


_SCALE = {"k": 1e3, "thousand": 1e3, "m": 1e6, "mn": 1e6, "million": 1e6, "b": 1e9, "bn": 1e9,
          "billion": 1e9, "t": 1e12, "tn": 1e12, "trillion": 1e12}
_NUM_RE = re.compile(
    r"(?<![A-Za-z0-9_.])(\d[\d,]*(?:\.\d+)?)"
    r"(?:\s?(?:(k|m|mn|b|bn|t|tn|thousand|million|billion|trillion)\b|(亿|万)))?",
    re.I)
_CJK_SCALE = {"亿": 1e8, "万": 1e4}
_SPELLED = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
            "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13,
            "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18,
            "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60,
            "seventy": 70, "eighty": 80, "ninety": 90, "hundred": 100, "dozen": 12,
            "half": 50, "double": 2, "twice": 2, "triple": 3, "first": 1, "second": 2,
            "third": 3, "fourth": 4, "fifth": 5, "tenth": 10, "quarter": 25, "thousand": 1000,
            "thousands": 1000, "million": 1e6, "millions": 1e6, "billion": 1e9, "trillion": 1e12}
ALWAYS_OK_NUMBERS = {0.0, 1.0, 2.0}


def _key(v: float) -> float:
    return float(f"{v:.6g}")


def number_values(text: str) -> list[tuple[str, set[float]]]:
    """Each numeral in text with the values it may stand for (mantissa and scaled)."""
    out = []
    for m in _NUM_RE.finditer(text or ""):
        raw = m.group(1).rstrip(",")
        try:
            v = float(raw.replace(",", ""))
        except ValueError:
            continue
        vals = {_key(v)}
        if m.group(2):
            vals.add(_key(v * _SCALE[m.group(2).lower()]))
        if m.group(3):
            vals.add(_key(v * _CJK_SCALE[m.group(3)]))
        out.append((m.group(0).strip(), vals))
    return out


def allowed_numbers(texts: list[str], extra: set[float] | None = None) -> set[float]:
    allowed = set(ALWAYS_OK_NUMBERS) | {_key(x) for x in (extra or set())}
    for t in texts:
        for _, vals in number_values(t):
            allowed |= vals
        for w in words(t):
            if w in _SPELLED:
                allowed.add(_key(_SPELLED[w]))
    return allowed


def new_numbers(candidate: str, allowed: set[float]) -> list[str]:
    """Numerals in candidate that do not appear (in any scale) in the allowed set."""
    return [raw for raw, vals in number_values(candidate) if not (vals & allowed)]


def date_numbers(date_str: str) -> set[float]:
    """Year, month and day of a story date are always allowed numbers."""
    try:
        d = datetime.fromisoformat((date_str or "")[:10])
    except ValueError:
        return set()
    return {float(d.year), float(d.month), float(d.day), float(d.year - 1), float(d.year + 1)}


def prose_problems(text: str, *, allowed: set[float], copy_sources: list[str],
                   allow_question: bool = False) -> list[str]:
    """Checks every generated prose field gets. Empty list = clean."""
    reasons = []
    if has_url(text):
        reasons.append("contains a URL")
    if has_markdown(text):
        reasons.append("contains Markdown or HTML")
    h = hype_word(text)
    if h:
        reasons.append(f"uses the hype word '{h}'")
    fp = first_person(text, copy_sources)
    if fp:
        reasons.append(f"uses first person '{fp}'")
    if "!" in text or (not allow_question and "?" in _QUOTED_RE.sub(" ", text)):
        reasons.append("uses '!' or '?'")
    if _META_RE.search(text or ""):
        reasons.append("talks about the input instead of the news")
    nn = new_numbers(text, allowed)
    if nn:
        reasons.append(f"has numbers not in the input: {', '.join(nn[:4])}")
    run = copied_run(text, copy_sources)
    if run:
        reasons.append(f"copies the source phrase '{run}'")
    return reasons


# ---------------------------------------------------------------- deterministic text helpers

_BOILERPLATE = [
    r"The post .{0,200}? appeared first on .{0,120}?\.?$",
    r"\b(Continue reading|Read more|Read the full story|Read full article)\b.*$",
    r"\[(?:…|\.\.\.|&#8230;)\]",
    r"Article URL:.*$",
    r"Comments URL:.*$",
    r"\bPoints: \d+.*$",
    r"# Comments: \d+.*$",
]


def clean_text(raw: str) -> str:
    """Feed description -> plain text: drop tags, entities, URLs and feed boilerplate."""
    t = html.unescape(raw or "")
    t = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", t, flags=re.S | re.I)
    t = re.sub(r"<[^>]+>", " ", t)
    t = html.unescape(t)
    t = norm_ws(t)
    for pat in _BOILERPLATE:
        t = re.sub(pat, "", t, flags=re.I)
    t = re.sub(r"https?://\S+|\bwww\.\S+", "", t)
    t = norm_ws(t).strip(" -–—|")
    return t


def truncate_sentences(text: str, max_words: int) -> str:
    """Whole sentences up to max_words; a single overlong sentence is cut at a word with '…'."""
    out: list[str] = []
    count = 0
    for s in sentences(text):
        n = word_count(s)
        if out and count + n > max_words:
            break
        if not out and n > max_words:
            cut = " ".join(s.split()[:max_words]).rstrip(",;:")
            return cut + "…"
        out.append(s)
        count += n
    return " ".join(out)


# ---------------------------------------------------------------- CLI


def _main(argv=None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description="Show which AI providers work here.")
    ap.add_argument("--check", action="store_true", help="list providers and whether they are usable")
    ap.add_argument("--ping", action="store_true", help="also make a tiny live call to each usable one")
    ap.add_argument("--providers", default="anthropic,cli:claude,cli:agy,cli:grok,github,none")
    a = ap.parse_args(argv)
    for spec in a.providers.split(","):
        p = make_provider(spec)
        ok, why = p.available()
        line = f"{p.name:12} {'OK ' if ok else 'NO '} {why}"
        if ok and a.ping and not isinstance(p, NoneProvider):
            t0 = time.time()
            try:
                out = p.complete_json("Reply with JSON only.", 'Return {"ok": true}.',
                                      {"type": "object", "properties": {"ok": {"type": "boolean"}},
                                       "required": ["ok"], "additionalProperties": False})
                line += f"  ping: {out} in {time.time() - t0:.1f}s"
            except AIError as e:
                line += f"  ping FAILED: {e}"
        print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
