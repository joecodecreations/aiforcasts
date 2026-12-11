"""Agent research pass: ask AI agents on Joey's machines (via Orbital Agents) to find the
month's notable AI events per field, as JSON Lines with a source URL each.

This is the "AI layer" for discovery. Nothing an agent returns is trusted: every line is
saved raw to data/research/raw/<YYYY-MM>-<field>.jsonl and only becomes a story after
pipeline.import_research checks the URL loads, the date fits, and it isn't a duplicate.

    python -m pipeline.research --months 2025-12..2026-12 --fields math,biology \\
        --targets gaming-pc:claude,josephs-macbook-pro:gemini --parallel 3
"""
from __future__ import annotations

import argparse
import itertools
import json
import os
import re
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date
from pathlib import Path

from pipeline.common import DATA, categories

RAW = DATA / "research" / "raw"
ORBITAL = os.environ.get("ORBITAL_BIN", str(Path.home() / ".local/bin/orbital"))

FIELD_HINTS = {
    "math": "AI in mathematics: theorem proving, olympiad/Putnam results, formal verification (Lean), AI-assisted proofs or discoveries, math benchmarks",
    "biology": "AI in biology and medicine: protein design/structure, drug discovery, genomics, clinical AI, FDA decisions on AI devices, medical imaging",
    "science": "AI in physical sciences: physics, chemistry, materials discovery, weather and climate models, fusion, astronomy, quantum",
    "security": "AI and cybersecurity: AI-found vulnerabilities, AI-powered malware/fraud/deepfakes, data leaks at AI companies, security products and defenses",
    "hacking": "Hacking AI systems and AI used for hacking: jailbreaks, prompt injection, model exfiltration, red-team results, AI in CTFs and exploit development",
    "policy": "AI policy and regulation: legislation, executive actions, regulators, export controls, international agreements",
    "legal": "AI and the law: major AI lawsuits and court rulings (copyright, liability, privacy), lawyers sanctioned for AI-hallucinated citations, courts and bar associations issuing AI rules, legal AI tools and law-firm adoption (Harvey, CoCounsel, Lexis+ AI, Westlaw), AI on the bar exam and legal benchmarks",
    "robotics": "Robotics and embodied AI: humanoids, robotaxis/self-driving milestones, robot foundation models, drones",
    "hardware": "AI chips and compute: GPU/TPU/accelerator launches, data-center and power deals, chip export rules, supercomputers",
    "funding": "AI funding and deals: major rounds, valuations, acquisitions, IPOs, big partnerships with dollar figures",
    "companies": "Official company announcements from AI labs and big tech (OpenAI, Anthropic, Google/DeepMind, Meta, Microsoft, Apple, Amazon, xAI, Nvidia, Mistral): leadership changes, strategy, products, reorganizations",
    "models": "New AI model releases and major capability results: frontier LLMs, open-weight models, image/video/audio models, notable benchmark results",
    "safety": "AI safety and alignment: safety research results, evaluations, incidents, lab safety policies, notable statements",
    "open-source": "Open-source AI: open-weight model releases, major open-source tools and libraries, licensing changes",
    "products": "AI products and agents people use: assistant features, coding agents, AI browsers and search, major app launches",
    "society": "AI and society: jobs and layoffs attributed to AI, education, creative industries, misinformation, public opinion",
    "research": "Notable AI research results and papers that got wide attention (architectures, training methods, interpretability, scaling)",
}

PROMPT = """Research task (use web search; do not edit any files).
Find the {n} most significant real news events from {month_name} about {hint}.
Rules:
- Only events that actually happened in {month_name} ({start} to {end}) and that you can back with a working URL.
- The URL must be the primary source: the official announcement, the paper, or the original news report (not an aggregator, not a social post, not Wikipedia).
- One line per distinct event; no duplicates of the same event.
Output ONLY JSON Lines (one JSON object per line), no prose, no code fences, exactly these keys:
{{"date":"YYYY-MM-DD","title":"factual headline","url":"https://...","publisher":"name","category":"{field}"}}
"""


def month_range(spec: str) -> list[str]:
    a, _, b = spec.partition("..")
    b = b or a
    y, m = map(int, a.split("-"))
    yb, mb = map(int, b.split("-"))
    out = []
    while (y, m) <= (yb, mb):
        out.append(f"{y:04d}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def month_bounds(month: str) -> tuple[date, date]:
    y, m = map(int, month.split("-"))
    start = date(y, m, 1)
    end = date(y + (m == 12), 1 if m == 12 else m + 1, 1)
    return start, date.fromordinal(end.toordinal() - 1)


JSON_LINE = re.compile(r"\{[^{}]*\"url\"[^{}]*\}")


def parse_lines(text: str) -> list[dict]:
    out = []
    for m in JSON_LINE.finditer(text):
        try:
            obj = json.loads(m.group(0))
        except json.JSONDecodeError:
            continue
        if isinstance(obj.get("url"), str) and obj["url"].startswith("http"):
            out.append(obj)
    return out


def run_job(target: str, month: str, field: str, n: int, timeout: int) -> tuple[str, list[dict], str]:
    machine, _, agent = target.partition(":")
    start, end = month_bounds(month)
    prompt = PROMPT.format(n=n, month_name=start.strftime("%B %Y"), hint=FIELD_HINTS[field],
                           start=start.isoformat(), end=end.isoformat(), field=field)
    cmd = [ORBITAL, "agents", "run", "--on", machine, "--title", f"aiforcasts research {month} {field}",
           "--no-track", "--wait"]
    if agent:
        cmd += ["--agent", agent]
    cmd.append(prompt)
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        text = p.stdout + "\n" + p.stderr
    except subprocess.TimeoutExpired:
        return target, [], "timeout"
    rows = parse_lines(text)
    if not rows:
        err = "no rows"
        if re.search(r"not signed in|authenticate|expired|login", text, re.I):
            err = "auth"
        return target, [], err + ": " + text.strip()[-300:]
    return target, rows, ""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--months", required=True, help="YYYY-MM or YYYY-MM..YYYY-MM")
    ap.add_argument("--fields", default=",".join(FIELD_HINTS))
    ap.add_argument("--targets", default="josephs-macbook-pro:gemini",
                    help="comma list of machine:agent (round-robin; a target that fails auth is dropped)")
    ap.add_argument("--per-job", type=int, default=12)
    ap.add_argument("--parallel", type=int, default=3)
    ap.add_argument("--timeout", type=int, default=900)
    ap.add_argument("--redo", action="store_true")
    a = ap.parse_args()

    valid = {c["slug"] for c in categories()}
    fields = [f for f in a.fields.split(",") if f in FIELD_HINTS and f in valid]
    RAW.mkdir(parents=True, exist_ok=True)
    jobs = [(m, f) for m in month_range(a.months) for f in fields
            if a.redo or not (RAW / f"{m}-{f}.jsonl").exists()]
    targets = [t for t in a.targets.split(",") if t]
    dead: set[str] = set()
    lock = threading.Lock()
    rr = itertools.cycle(targets)
    stats = {"jobs": len(jobs), "ok": 0, "rows": 0, "failed": 0}
    print(json.dumps({"queued": len(jobs), "targets": targets}), flush=True)

    def pick() -> str | None:
        with lock:
            for _ in range(len(targets)):
                t = next(rr)
                if t not in dead:
                    return t
        return None

    def work(job):
        month, field = job
        for _attempt in range(len(targets)):
            t = pick()
            if not t:
                return job, None, "no live targets"
            target, rows, err = run_job(t, month, field, a.per_job, a.timeout)
            if rows:
                return job, (target, rows), ""
            if err.startswith("auth"):
                with lock:
                    dead.add(t)
                print(f"target {t} dropped: {err[:160]}", file=sys.stderr, flush=True)
                continue
            return job, None, f"{t}: {err[:200]}"
        return job, None, "all targets failed"

    with ThreadPoolExecutor(max_workers=a.parallel) as pool:
        futs = [pool.submit(work, j) for j in jobs]
        for fut in as_completed(futs):
            (month, field), res, err = fut.result()
            if res:
                target, rows = res
                with open(RAW / f"{month}-{field}.jsonl", "w", encoding="utf-8") as f:
                    for r in rows:
                        r["_agent"] = target
                        r["_month"] = month
                        r["_field"] = field
                        f.write(json.dumps(r, ensure_ascii=False) + "\n")
                stats["ok"] += 1
                stats["rows"] += len(rows)
                print(f"ok {month} {field}: {len(rows)} rows via {target}", flush=True)
            else:
                stats["failed"] += 1
                print(f"FAIL {month} {field}: {err}", flush=True)
    print(json.dumps(stats))
    return 0


if __name__ == "__main__":
    sys.exit(main())
