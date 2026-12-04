#!/usr/bin/env bash
# Paid-model smoke pair, explicit layouts. Requires key in caller environment.
set -euo pipefail
HERE=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
if (( $# == 0 )); then echo 'Usage: e.sh --context CONTEXT --exclusive-pools --outdir DIR' >&2; exit 2; fi
for layout in local split; do
  timeout --signal=TERM --kill-after=60s 600s python3 "$HERE/real_run.py" "$@" --layout "$layout" --rounds 3
done
