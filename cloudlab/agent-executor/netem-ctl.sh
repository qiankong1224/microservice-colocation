#!/usr/bin/env bash
# Run on the configured control host. Delay is additional RTT, not one-way delay.
set -euo pipefail
HERE=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
case "${1:-}" in
  plan|status|run) exec python3 "$HERE/../online-boutique/netem.py" "$@" ;;
  *) echo 'Usage: netem-ctl.sh plan|status|run --delay 5|10 [-- bounded-command ...]' >&2
     echo 'Legacy on/off is retired. Review private-NIC plan, approval and probe prerequisites first.' >&2
     exit 2 ;;
esac
