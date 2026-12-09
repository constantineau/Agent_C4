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
remote="" help=""
args=("$@")
for ((i = 0; i < $#; i++)); do
  case "${args[$i]}" in
    --timeline) timeline="${args[$((i + 1))]}" ;;
    --timeline=*) timeline="${args[$i]#*=}" ;;
    --out) out="${args[$((i + 1))]}" ;;
    --out=*) out="${args[$i]#*=}" ;;
    --replay-url | --replay-url=*) remote=1 ;;
    --help | -h) help=1 ;;
  esac
done
mkdir -p "$out" "$here/node_modules"
out="$(cd "$out" && pwd)"
case "$out/" in "$repo"/*) echo "--out must be outside the repo: $out" >&2; exit 2 ;; esac

# The repo and the timeline go in read only; only node_modules (gitignored) and --out are writable.
# Paths are mounted at the same place, so every path printed means the same thing on the host.
# With --replay-url (a server already running) or --help, no timeline is needed or mounted.
mounts=(-v "$repo:$repo:ro" -v "$here/node_modules:$here/node_modules" -v "$out:$out")
pass=(--out "$out")
if [[ -z $remote && -z $help ]]; then
  [[ -d $timeline ]] || { echo "timeline not found: $timeline (give --timeline DIR or --replay-url URL)" >&2; exit 2; }
  timeline="$(cd "$timeline" && pwd)"
  mounts+=(-v "$timeline:$timeline:ro")
  pass+=(--timeline "$timeline")
fi

# node_modules is reinstalled whenever its playwright is not the pinned one (= the image's).
exec docker run --rm --init --ipc=host --network host "${mounts[@]}" \
  -w "$here" -e PW_PINNED="$pw" "$image" \
  bash -c 'have=$(node -p "require(\"./node_modules/playwright/package.json\").version" 2>/dev/null || true)
    if [ "$have" != "$PW_PINNED" ]; then
      echo "installing playwright $PW_PINNED (had: ${have:-none})" >&2
      npm ci --no-audit --no-fund --no-update-notifier --loglevel=error >/dev/null
    fi
    exec node src/cli.mjs "$@"' \
  ipad-check "${args[@]}" "${pass[@]}"
