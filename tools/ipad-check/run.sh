#!/usr/bin/env bash
# One command: the race console in Safari's engine (WebKit) on iPad profiles, on a Race Rewind
# replay. Runs inside the official Playwright image (pinned to package.json's version), so the
# host needs no WebKit libraries. Starts its own replay server inside the container.
#   bash tools/ipad-check/run.sh [--out DIR] [--timeline DIR] [--replay-url URL]
#   bash tools/ipad-check/run.sh --help
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo="$(cd "$here/../.." && pwd)"
pw="$(sed -n 's/.*"playwright": *"\([0-9.]*\)".*/\1/p' "$here/package.json")"
image="mcr.microsoft.com/playwright:v${pw}-noble"

timeline=/home/constantineau/backups/replay-jul18/timeline-fullrace
out=/mnt/data/c4-wt/ipad-check-out
args=("$@")
for ((i = 0; i < $#; i++)); do
  case "${args[$i]}" in
    --timeline) timeline="${args[$((i + 1))]}" ;;
    --timeline=*) timeline="${args[$i]#*=}" ;;
    --out) out="${args[$((i + 1))]}" ;;
    --out=*) out="${args[$i]#*=}" ;;
  esac
done
timeline="$(cd "$timeline" && pwd)"
mkdir -p "$out" "$here/node_modules"
out="$(cd "$out" && pwd)"
case "$out/" in "$repo"/*) echo "--out must be outside the repo: $out" >&2; exit 2 ;; esac

# The repo and the timeline go in read only; only node_modules (gitignored) and --out are writable.
# Paths are mounted at the same place, so every path printed means the same thing on the host.
exec docker run --rm --init --ipc=host --network host \
  -v "$repo:$repo:ro" -v "$here/node_modules:$here/node_modules" \
  -v "$timeline:$timeline:ro" -v "$out:$out" \
  -w "$here" "$image" \
  bash -c '[ -f node_modules/playwright/package.json ] || npm ci --no-audit --no-fund --loglevel=error >/dev/null; exec node src/cli.mjs "$@"' \
  ipad-check "${args[@]}" --timeline "$timeline" --out "$out"
