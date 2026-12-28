#!/usr/bin/env bash
# Retention for logs and per-run audit artifacts.
#
#   scripts/cleanup.sh [--dry-run]
#
# Env: LOG_RETENTION_DAYS       delete audit logs older than this (default 14)
#      ARTIFACT_RETENTION_DAYS  delete output/audit/runs/<run> folders older than this (default 30)
#      KEEP_MIN_RUNS            always keep the newest N run folders (default 5)
# The disputes database, latest_run.json and run_history.csv are never deleted.
set -euo pipefail

SCRIPT_NAME=cleanup
# shellcheck source=scripts/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

DRY_RUN=0
if [[ "${1:-}" == "--dry-run" ]]; then
  DRY_RUN=1
fi
LOG_DAYS="${LOG_RETENTION_DAYS:-14}"
ART_DAYS="${ARTIFACT_RETENTION_DAYS:-30}"
KEEP_MIN="${KEEP_MIN_RUNS:-5}"
RUNS_DIR="$OUTPUT_DIR/runs"

remove() {
  if (( DRY_RUN )); then
    log INFO "would delete $1"
  else
    rm -rf -- "$1"
  fi
}

logs_removed=0
if [[ -d "$LOG_DIR" ]]; then
  while IFS= read -r f; do
    remove "$f"
    logs_removed=$((logs_removed + 1))
  done < <(find "$LOG_DIR" -maxdepth 1 -type f -name 'audit_*.log' -mtime +"$LOG_DAYS")
fi

runs_removed=0
if [[ -d "$RUNS_DIR" ]]; then
  # newest KEEP_MIN run folders are protected regardless of age (names sort by timestamp)
  mapfile -t protected < <(find "$RUNS_DIR" -mindepth 1 -maxdepth 1 -type d | sort -r | head -n "$KEEP_MIN")
  while IFS= read -r d; do
    keep=0
    for p in "${protected[@]}"; do
      if [[ "$p" == "$d" ]]; then
        keep=1
      fi
    done
    if (( keep == 0 )); then
      remove "$d"
      runs_removed=$((runs_removed + 1))
    fi
  done < <(find "$RUNS_DIR" -mindepth 1 -maxdepth 1 -type d -mtime +"$ART_DAYS")
fi

mode="deleted"
if (( DRY_RUN )); then
  mode="would delete"
fi
log INFO "cleanup: ${mode} ${logs_removed} log(s) older than ${LOG_DAYS}d and ${runs_removed} run folder(s) older than ${ART_DAYS}d (newest ${KEEP_MIN} kept)"
