#!/bin/sh
# Normal installs cut over to a privately validated new core. Pure extension
# releases switch only declarations; both paths hold the same installation lock.
set -e
cd "$(dirname "$0")/.."
case "$#:${1:-}" in
  0:) exec python3 scripts/extension_release.py --full ;;
  1:--extensions-only) exec python3 scripts/extension_release.py ;;
  *:--prune) shift; exec python3 scripts/extension_release.py --prune "$@" ;;
  *) echo 'usage: dev-install.sh [--extensions-only | --prune [--apply --confirm-quiescent]]' >&2; exit 2 ;;
esac
