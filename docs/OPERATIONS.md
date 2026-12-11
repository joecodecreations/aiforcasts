# AIForcasts operations

## What runs where

| Piece | Where | When |
|---|---|---|
| News desk (`.github/workflows/ingest.yml`) | GitHub Actions | 11:17, 17:17, 23:17 UTC (6am / noon / 6pm ET) and on demand |
| Site build + deploy (`.github/workflows/pages.yml`) | GitHub Actions → GitHub Pages | every push to `main`, and after each news-desk run |
| IndexNow ping (Bing, Yandex, …) | end of each news-desk run | new story URLs + their day pages |
| One-year backfill (Hacker News + feeds) | Joey's Mac, `python -m pipeline.backfill_hn` | once, resumable |
| Backfill AI summaries | Joey's Mac / Orbital agents, `python -m pipeline.summarize --provider cli:…` | once, resumable |
| Agent research pass (stories HN misses) | Orbital agents (`gaming-pc:claude`, `josephs-macbook-pro:gemini`), `python -m pipeline.research` | once for the backfill, then optional weekly |

## The layers

1. **Deterministic**: fixed source list (`config/feeds.yaml`) + Hacker News; AI-relevance rules; URL canonicalization; dedupe/clustering; keyword categories (`config/categories.yaml`); entity tags (`config/entities.yaml`); importance score; publisher image + description.
2. **AI**: writes `summary`, `key_points`, `why_it_matters`, may tidy the headline and pick the category from the fixed list. Every answer is validated (lengths, enum, copy guard). Providers in order: Anthropic (only if the `ANTHROPIC_API_KEY` repo secret exists) → GitHub Models (free, built into Actions) → none (publisher's own description).
3. **Agent research** (backfill): agents propose events + URLs as JSON Lines; `pipeline.import_research` keeps only those whose URL loads, whose date fits, and that aren't duplicates.

## Common tasks

```bash
cd ~/projects/aiforcasts
.venv/bin/python web/build.py && .venv/bin/python tools/check_site.py   # build + check locally
gh workflow run ingest.yml -R joecodecreations/aiforcasts                # run the news desk now
gh run list -R joecodecreations/aiforcasts --limit 5                      # see recent runs
```

Write a prediction: copy `content/predictions/_template.md` → `content/predictions/YYYY-MM-DD-slug.md`, remove `draft: true`, push.

## Accounts

- Repo: `joecodecreations/aiforcasts` (public). Pages: GitHub Actions source, custom domain aiforcasts.com, HTTPS enforced.
- Domain: aiforcasts.com at Namecheap (login trushafty38). A records → GitHub Pages IPs, `www` CNAME → joecodecreations.github.io.
- Analytics / Search Console: weboaster@gmail.com (see ACCOUNTS_MAP.md).
