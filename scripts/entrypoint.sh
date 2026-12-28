#!/usr/bin/env bash
# Container entrypoint.
#   audit [args]   one audit run (default for `docker compose run`)
#   scheduler      run the audit every AUDIT_INTERVAL_SECONDS (default 86400) + retention cleanup
#   health         healthcheck
#   diagnose       incident summary
#   anything else  executed as-is
set -euo pipefail

SCRIPT_NAME=entrypoint
# shellcheck source=scripts/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
cd "$ROOT"

mode="${1:-scheduler}"
[[ $# -gt 0 ]] && shift

case "$mode" in
  audit)
    exec scripts/run_audit.sh "$@"
    ;;
  scheduler)
    interval="${AUDIT_INTERVAL_SECONDS:-86400}"
    log INFO "scheduler: running the audit every ${interval}s"
    while true; do
      scripts/run_audit.sh "$@" || log ERROR "scheduled audit run failed (see logs/)"
      scripts/cleanup.sh || log WARNING "cleanup failed"
      sleep "$interval"
    done
    ;;
  health)
    exec scripts/healthcheck.sh
    ;;
  diagnose)
    exec python -m payaudit diagnose "$@"
    ;;
  *)
    exec "$mode" "$@"
    ;;
esac
