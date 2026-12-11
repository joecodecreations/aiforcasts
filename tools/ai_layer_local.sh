#!/bin/zsh
# AIForcasts AI layer on Joey's Mac ($0: Gemini via Antigravity, then Grok, on Joey's subscriptions).
#
# GitHub Actions (ingest.yml) collects the news 3x a day. If no AI secret is set there, new
# stories go out with the publisher's own description. This job runs ~35 min after each
# Actions run (launchd: tools/com.aiforcasts.ai-layer.plist), writes the AI summaries and the
# daily briefing, and pushes; the push triggers a site rebuild.
#
# It works in its own clone ($AIF_AI_CLONE) so it never touches the dev checkout.
#   tools/ai_layer_local.sh            # run once now
#   tail -f ~/.local/share/aiforcasts-ai/ai_layer.log
set -euo pipefail

export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:$PATH"
DEV="$HOME/projects/aiforcasts"
CLONE="${AIF_AI_CLONE:-$HOME/.local/share/aiforcasts-ai/repo}"
STATE="$(dirname "$CLONE")"
PY="$DEV/.venv/bin/python"
export AIF_AI_PROVIDERS="${AIF_AI_PROVIDERS:-cli:agy,cli:grok,none}"

mkdir -p "$STATE"
exec >>"$STATE/ai_layer.log" 2>&1
echo "=== $(date -u +%FT%TZ) start (providers: $AIF_AI_PROVIDERS)"

LOCK="$STATE/lock"
if ! mkdir "$LOCK" 2>/dev/null; then
  echo "another run is active; exiting"
  exit 0
fi
trap 'rmdir "$LOCK"' EXIT

if [ ! -d "$CLONE/.git" ]; then
  git clone -q git@github.com:joecodecreations/aiforcasts.git "$CLONE"
fi
cd "$CLONE"
git fetch -q origin main
git reset -q --hard origin/main
# Reuse the enrich cache from the dev checkout (it's gitignored).
mkdir -p data/cache
[ -f "$DEV/data/cache/enrich.jsonl" ] && cp "$DEV/data/cache/enrich.jsonl" data/cache/enrich.jsonl || true

since="$(date -u -v-4d +%F)"
"$PY" -m pipeline.summarize --since "$since" --upgrade-fallbacks --workers 3 --spread || echo "summarize failed: $?"
# Good AI / Bad AI outlook for stories that still only have the rules score (older backfill etc.).
"$PY" -m pipeline.outlook --ai --spread --workers 2 --limit 400 || echo "outlook failed: $?"
"$PY" -m pipeline.digest --day "$(date -u +%F)" --upgrade-fallbacks || echo "digest today failed"
"$PY" -m pipeline.digest --day "$(date -u -v-1d +%F)" --upgrade-fallbacks || echo "digest yesterday failed"
# Month recap for the current month (refreshes as the month fills in).
"$PY" -m pipeline.digest --month "$(date -u +%Y-%m)" || echo "digest month failed"

git add data/stories
[ -d data/digests ] && git add data/digests
if git diff --cached --quiet; then
  echo "nothing new"
  exit 0
fi
n=$(git diff --cached --name-only | wc -l | tr -d ' ')
git -c user.name="aiforcasts-ai-mac" -c user.email="41898282+github-actions[bot]@users.noreply.github.com" \
  commit -q -m "AI layer (Mac): summaries + briefings, $n files, $(date -u +'%F %H:%M') UTC"
for attempt in 1 2 3; do
  if git pull -q --rebase origin main && git push -q origin HEAD:main; then
    echo "pushed $n files"
    exit 0
  fi
  sleep 20
done
echo "push failed"
exit 1
