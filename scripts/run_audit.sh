#!/usr/bin/env bash
# End-to-end audit run with a timestamped log and log rotation.
#
#   scripts/run_audit.sh [--as-of YYYY-MM-DD] [other `python -m payaudit audit` options]
#
# Steps: bootstrap sources if absent -> audit -> dashboard -> rotate logs.
# Env:   PAYAUDIT_LOG_DIR   log folder (default logs/)
#        LOG_KEEP           newest audit logs to keep (default 30)
#        BOOTSTRAP_DATA     1 = generate the synthetic sources when they are missing (default 1)
#        SKIP_DASHBOARD     1 = do not rebuild the dashboard
# Exit:  the audit's exit code (0 success, 1 run failed).
set -euo pipefail

SCRIPT_NAME=run_audit
# shellcheck source=scripts/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

PY="$(find_python)"
LOG_KEEP="${LOG_KEEP:-30}"
INVOICE_CSV="$(abs_path "${PAYAUDIT_INVOICE_CSV:-data/invoice_lines.csv}")"
mkdir -p "$LOG_DIR"
LOG_FILE="$LOG_DIR/audit_$(date -u +%Y%m%dT%H%M%SZ).log"
export PAYAUDIT_LOG_FILE="$LOG_FILE"
cd "$ROOT"

rotate_logs() {
  local removed=0 old
  while IFS= read -r old; do
    rm -f -- "$old"
    removed=$((removed + 1))
  done < <(find "$LOG_DIR" -maxdepth 1 -type f -name 'audit_*.log' | sort -r | tail -n +"$((LOG_KEEP + 1))")
  log INFO "log rotation: kept newest ${LOG_KEEP}, removed ${removed}"
}

{
  log INFO "run start: log ${LOG_FILE}, python ${PY}"
  if [[ "${BOOTSTRAP_DATA:-1}" == "1" ]]; then
    if [[ ! -f "$ROOT/data/payments.db" ]]; then
      log INFO "bootstrap: payments database missing, generating synthetic sources"
      "$PY" generate_data.py
    fi
    if [[ ! -f "$INVOICE_CSV" ]]; then
      log INFO "bootstrap: invoice file missing, building it"
      "$PY" -m payaudit generate-invoices
    fi
  fi
} 2>&1 | tee -a "$LOG_FILE"

set +e
"$PY" -m payaudit audit "$@" 2>&1 | tee -a "$LOG_FILE"
rc=${PIPESTATUS[0]}
set -e

if [[ "${SKIP_DASHBOARD:-0}" != "1" ]]; then
  if ! "$PY" -m payaudit dashboard 2>&1 | tee -a "$LOG_FILE"; then
    log WARNING "dashboard build failed" | tee -a "$LOG_FILE"
  fi
fi

rotate_logs 2>&1 | tee -a "$LOG_FILE"
if [[ "$rc" -eq 0 ]]; then
  log INFO "run finished OK" | tee -a "$LOG_FILE"
else
  log ERROR "run FAILED (exit ${rc}); next: scripts/healthcheck.sh and python -m payaudit diagnose" | tee -a "$LOG_FILE"
fi
exit "$rc"
