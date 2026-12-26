#!/usr/bin/env bash
# Run on the device/network that will use the subscriptions.
# Loads the complete deduped pool saved by GitHub Actions (dist/all.yaml),
# validates only a small random sample with local mihomo, then renames and
# publishes the nodes that actually connected from this network.
set -euo pipefail
cd "$(dirname "$0")/.."

BIN="${MIHOMO:-/tmp/mihomo-$(uname -m)}"
if [ ! -x "$BIN" ]; then
  python3 scripts/fetch_mihomo.py "$BIN"
fi

if [ "${USE_LOCAL_POOL:-0}" != "1" ]; then
  POOL_URL="${POOL_URL:-https://raw.githubusercontent.com/nilvox/node-subscription/main/dist/all.yaml}"
  META_URL="${META_URL:-https://raw.githubusercontent.com/nilvox/node-subscription/main/dist/pool-stats.json}"
  mkdir -p dist
  curl -fsSL --retry 3 --max-time 60 "$POOL_URL" -o dist/all.yaml.tmp
  mv dist/all.yaml.tmp dist/all.yaml
  if curl -fsSL --retry 3 --max-time 60 "$META_URL" -o dist/pool-stats.json.tmp; then
    mv dist/pool-stats.json.tmp dist/pool-stats.json
  else
    rm -f dist/pool-stats.json.tmp
  fi
fi

if [ ! -s dist/all.yaml ]; then
  echo "缺少 dist/all.yaml 去重池，请先等 GitHub Actions 更新或设置 USE_LOCAL_POOL=1" >&2
  exit 1
fi

SAMPLE_SIZE="${SAMPLE_SIZE:-150}" python3 scripts/update.py --validate-pool --mihomo "$BIN"
