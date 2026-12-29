#!/usr/bin/env bash
# The gate CI calls and a person can run.
#   ci/run.sh [all|guard [base]]
set -euo pipefail
cd "$(dirname "$0")/.."

stage_guard() (
  base=$(mktemp -d)
  trap 'rm -rf "$base"' EXIT
  git archive "${1:-main}" | tar -xf - -C "$base"
  [ -f "$base/ci/guard.py" ] || { echo "ok: ${1:-main} has no guard yet"; exit 0; }
  python3 -I "$base/ci/guard.py" "$base" "$PWD"
)

case "${1:-all}" in
  guard) stage_guard "${2:-main}" ;;
  all)
    python3 -I ci/guard.py --self-test
    python3 -I ci/pins.py || true
    python3 -I ci/home_paths.py
    for rule in kinds dropped-column new-column split-trimmed batch-start; do python3 -I ci/sql_lint.py "$rule"; done
    ;;
  *) echo "unknown stage: $1"; exit 2 ;;
esac
