#!/usr/bin/env bash
# Health of the audit service, from the last run's metadata and log.
#
#   scripts/healthcheck.sh            (also the Docker HEALTHCHECK)
#
# Checks (thresholds are whole numbers, set by env):
#   last_run_status   latest_run.json status == SUCCESS
#   run_age           finished <= HEALTH_MAX_AGE_HOURS ago          (default 26)
#   data_freshness    source lag <= HEALTH_MAX_DATA_LAG_DAYS days    (default 3)
#   run_duration      duration <= HEALTH_MAX_DURATION_SECONDS        (default 120)
#   log_errors        ERROR lines in the run log <= HEALTH_MAX_ERRORS (default 0)
# Exit: 0 healthy, 1 unhealthy, 2 no run metadata found.
set -euo pipefail

SCRIPT_NAME=healthcheck
# shellcheck source=scripts/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

PY="$(find_python)"
META="$OUTPUT_DIR/latest_run.json"
MAX_AGE_HOURS="${HEALTH_MAX_AGE_HOURS:-26}"
MAX_LAG_DAYS="${HEALTH_MAX_DATA_LAG_DAYS:-3}"
MAX_DURATION="${HEALTH_MAX_DURATION_SECONDS:-120}"
MAX_ERRORS="${HEALTH_MAX_ERRORS:-0}"

if [[ ! -s "$META" ]]; then
  log ERROR "UNHEALTHY: no run metadata at ${META}"
  exit 2
fi

status="" age_minutes="" lag_days="" duration_ms="" log_file="" error_type=""
while IFS='=' read -r key value; do
  value="${value%$'\r'}"   # python.exe on Windows ends lines with CRLF
  case "$key" in
    status) status="$value" ;;
    age_minutes) age_minutes="$value" ;;
    lag_days) lag_days="$value" ;;
    duration_ms) duration_ms="$value" ;;
    log_file) log_file="$value" ;;
    error_type) error_type="$value" ;;
  esac
done < <("$PY" - "$META" <<'PYEOF'
import json, sys
from datetime import datetime, timezone
m = json.load(open(sys.argv[1], encoding="utf-8"))
fin = m.get("finished_at")
age = ""
if fin:
    t = datetime.strptime(fin, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    age = int((datetime.now(timezone.utc) - t).total_seconds() // 60)
lag = m.get("data_lag_days")
print(f"status={m.get('status', '')}")
print(f"age_minutes={age}")
print(f"lag_days={'' if lag is None else int(lag)}")
print(f"duration_ms={int(float(m.get('duration_seconds') or 0) * 1000)}")
print(f"log_file={m.get('log_file') or ''}")
print(f"error_type={m.get('error_type') or ''}")
PYEOF
)

failures=0
check() {  # name ok(0/1) detail
  if [[ "$2" -eq 0 ]]; then
    log INFO "CHECK $1 OK - $3"
  else
    log ERROR "CHECK $1 FAIL - $3"
    failures=$((failures + 1))
  fi
}

[[ "$status" == "SUCCESS" ]] && rc=0 || rc=1
check last_run_status "$rc" "status=${status}${error_type:+ error=${error_type}}"

if [[ -n "$age_minutes" ]] && (( age_minutes <= MAX_AGE_HOURS * 60 )); then rc=0; else rc=1; fi
check run_age "$rc" "finished ${age_minutes:-?} min ago (limit ${MAX_AGE_HOURS}h)"

if [[ -z "$lag_days" ]]; then
  check data_freshness 1 "no freshness data (run did not complete)"
else
  (( lag_days <= MAX_LAG_DAYS )) && rc=0 || rc=1
  check data_freshness "$rc" "source lag ${lag_days} day(s) (limit ${MAX_LAG_DAYS})"
fi

(( duration_ms <= MAX_DURATION * 1000 )) && rc=0 || rc=1
check run_duration "$rc" "duration ${duration_ms} ms (limit ${MAX_DURATION}s)"

if [[ -z "$log_file" || ! -f "$log_file" ]]; then
  log_file="$(find "$LOG_DIR" -maxdepth 1 -type f -name 'audit_*.log' 2>/dev/null | sort | tail -n 1 || true)"
fi
if [[ -n "$log_file" && -f "$log_file" ]]; then
  errors="$(grep -c '| ERROR ' "$log_file" || true)"
  (( errors <= MAX_ERRORS )) && rc=0 || rc=1
  check log_errors "$rc" "${errors} ERROR line(s) in $(basename "$log_file") (limit ${MAX_ERRORS})"
else
  log INFO "CHECK log_errors SKIP - no run log found in ${LOG_DIR}"
fi

if (( failures > 0 )); then
  log ERROR "UNHEALTHY: ${failures} check(s) failed; run: python -m payaudit diagnose"
  exit 1
fi
log INFO "HEALTHY"
exit 0
