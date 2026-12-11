# AIForcasts — https://aiforcasts.com

AI news sorted by field (math, biology, security, hacking, models, companies, chips, policy…), summarized in plain English three times a day, plus dated **predictions** about where AI is going.

Static site on GitHub Pages. Everything is in this repo:

| Path | What |
|---|---|
| `config/site.yaml` | Name, URL, GA4 measurement ID |
| `config/categories.yaml` | The fields and the keywords the classifier uses |
| `config/feeds.yaml` | News sources the pipeline reads |
| `data/stories/YYYY/MM/*.json` | One file per story (the site's source of truth) |
| `data/digests/` | Daily and monthly briefings |
| `content/predictions/*.md` | Prediction posts (copy `_template.md`) |
| `content/pages/*.md` | About and other pages |
| `pipeline/` | Deterministic ingest + AI summary layer |
| `web/` | Static site builder (`web/build.py`), templates, CSS/JS |
| `tools/check_site.py` | Build checks run in CI |

## Run locally

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python web/build.py && .venv/bin/python tools/check_site.py
cd _site && python3 -m http.server 8080
```

## Write a prediction

Copy `content/predictions/_template.md` to `content/predictions/YYYY-MM-DD-slug.md`, fill in the front matter, delete `draft: true`, commit and push. The site rebuilds automatically.
