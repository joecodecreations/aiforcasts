# AIForcasts operations

## What runs where

| Piece | Where | When |
|---|---|---|
| News desk (`.github/workflows/ingest.yml`) | GitHub Actions | 11:17, 17:17, 23:17 UTC (6am / noon / 6pm ET) and on demand |
| Site build + deploy (`.github/workflows/pages.yml`) | GitHub Actions → GitHub Pages | every push to `main`, and after each news-desk run |
| IndexNow ping (Bing, Yandex, …) | end of each news-desk run | new story URLs + their day pages |
| Local AI layer (`tools/ai_layer_local.sh`, launchd `com.aiforcasts.ai-layer`) | Joey's Mac, separate clone in `~/.local/share/aiforcasts-ai/repo` | 6:52, 12:52, 18:52 local: summaries, Good/Bad outlooks, digests; commits + pushes |
| Five-year backfill (Hacker News) | Joey's Mac, `python -m pipeline.backfill_hn` | once, resumable (2021-12-11 → today) |
| Agent research pass (stories HN misses) | Orbital agents (`josephs-macbook-pro:grok`, `:gemini`; `gaming-pc:*` once signed in), `python -m pipeline.research` then `python -m pipeline.import_research` | once for the backfill, then optional weekly |
| Superintelligence metrics (`python -m pipeline.metrics`) | Joey's Mac or Actions | weekly |

## The layers

1. **Deterministic**: fixed source list (`config/feeds.yaml`) + Hacker News + Anthropic's news pages; AI-relevance rules; URL canonicalization; dedupe/clustering; keyword categories (`config/categories.yaml`); entity tags (`config/entities.yaml`); importance score; publisher image + description; a rules-based Good AI / Bad AI outlook (`pipeline/outlook.py`) computed at build time for any story the AI hasn't scored.
2. **AI**: writes `summary`, `key_points`, `why_it_matters`, the `outlook` (`side` good/bad, `score` −100..100, `why`), may tidy the headline and pick the category from the fixed list. Every answer is validated (lengths, enum, copy guard, no invented numbers). Providers, in order: Anthropic API (only if the `ANTHROPIC_API_KEY` repo secret exists) → Claude Code CLI (only if the `CLAUDE_CODE_OAUTH_TOKEN` secret exists; make it with `claude setup-token`) → none. GitHub Models was shut down by GitHub on 2026-07-30, so with neither secret, Actions publishes the publisher's own description and the local AI layer upgrades it a few hours later with Gemini (`cli:agy`) and Grok (`cli:grok`).
3. **Agent research** (backfill): agents propose events + URLs as JSON Lines; `pipeline.import_research` keeps only those whose URL loads, whose date fits the month, that are about AI, and that aren't duplicates.

## Good AI vs Bad AI

- Every story has an outlook. `/good/` and `/bad/` (plus `/good/<field>/`, `/bad/<field>/`) list each side; the header switch shows all-time shares and remembers a reader's pick (localStorage), which filters story lists across the site.
- `/data/outlook.json` holds the numbers behind the switch and the `/data/` page (windows 7d → 5y, daily counts, fields, topics, notable stories).
- Backfill AI outlooks: `python -m pipeline.outlook --ai --provider cli:grok,cli:agy --spread --workers 3`. Compare rules vs AI: `python -m pipeline.outlook --stats`.

## Common tasks

```bash
cd ~/projects/aiforcasts
.venv/bin/python web/build.py && .venv/bin/python tools/check_site.py   # build + check locally (AIF_OUT=/tmp/x to build elsewhere)
gh workflow run ingest.yml -R joecodecreations/aiforcasts                # run the news desk now
gh run list -R joecodecreations/aiforcasts --limit 5                      # see recent runs
tail -f ~/.local/share/aiforcasts-ai/ai_layer.log                         # local AI layer log
```

Write a prediction: copy `content/predictions/_template.md` → `content/predictions/YYYY-MM-DD-slug.md`, remove `draft: true`, push. Add `stance: current` to mark it as the current stance. Optional `odds`, `si_timeline` and `calls` (each with `watch` keywords and optional `cats`) turn it into a forecast page with live news signals; see `2026-12-11-we-are-cooked.md`.

## Accounts

- Repo: `joecodecreations/aiforcasts` (public). Pages: GitHub Actions source, custom domain aiforcasts.com, HTTPS enforced.
- Domain at Namecheap. A/AAAA records → GitHub Pages IPs, `www` CNAME → joecodecreations.github.io.
- Which logins own the domain, Google Analytics, Search Console and Bing Webmaster Tools: see `~/projects/ACCOUNTS_MAP.md` on Joey's Mac (kept out of this public repo).
