#!/usr/bin/env bash
# Small baseline smoke pair. Extra arguments are explicit context/coordination/output.
set -euo pipefail
HERE=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
if (( $# == 0 )); then echo 'Usage: measure.sh --context CONTEXT --exclusive-pools --outdir DIR' >&2; exit 2; fi
for layout in local split; do
  timeout --signal=TERM --kill-after=60s 600s python3 "$HERE/run_ax.py" "$@" --layout "$layout" --rounds 2
done
