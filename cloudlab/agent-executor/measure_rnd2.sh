#!/usr/bin/env bash
# Deliberate repeated mock batch. Baseline only unless wrapped by calibrated netem.
set -euo pipefail
HERE=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
if [[ "${1:-}" != --run-batch ]]; then
  echo 'Usage: measure_rnd2.sh --run-batch --context CONTEXT --exclusive-pools --outdir DIR' >&2
  echo '12 runs x 20 rounds. Review experiment plan first; never wrap a long batch in a 15-minute netem lease.' >&2
  exit 2
fi
shift
ORDER=$(python3 -c "import random; xs=['local']*6+['split']*6; random.Random(1203).shuffle(xs); print(' '.join(xs))")
printf 'ORDER %s\n' "$ORDER"
for layout in $ORDER; do
  timeout --signal=TERM --kill-after=60s 600s python3 "$HERE/run_ax.py" "$@" --layout "$layout" --rounds 20
done
