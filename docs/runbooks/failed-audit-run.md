# Runbook: failed audit run

| | |
|---|---|
| **Signal** | `latest_run.json` status `FAILED`; `run_audit.sh` exit code 1; healthcheck `CHECK last_run_status FAIL`; alert issue "Audit alert &lt;date&gt;" |
| **Severity** | P1: no disputes are raised while the audit is down |
| **diagnose codes** | `AUDIT_RUN_FAILED`, `NO_RUN_METADATA`, `LOG_ERRORS` (data errors have their own runbook: [data source missing or stale](data-source-missing-or-stale.md)) |

## Symptoms
- The scheduled workflow run is red and an issue labelled `audit-alert` is open.
- The dashboard's "Last run status" tile is red and shows the error type and failing stage.
- `scripts/healthcheck.sh` exits 1 (or 2 if no run has ever completed).

## Diagnosis
```bash
python -m payaudit diagnose                        # root cause, matching runbook, next steps
cat output/audit/latest_run.json                   # status, failed_stage, error_type, error_message, stage_timings
ls -t logs/audit_*.log | head -1                   # newest run log
grep -n -B2 -A20 '| ERROR' "$(ls -t logs/audit_*.log | head -1)"   # traceback around the error
tail -n 5 output/audit/run_history.csv             # first failing run vs last good run
git log --oneline -5                               # did the code change? compare git_commit in the run record
```
In a container: `docker compose run --rm audit diagnose` and `docker compose logs --tail 100 audit`.

Read `failed_stage` first:

| failed_stage | Usually means | Go to |
|---|---|---|
| `extract` | database missing/unreachable, finance or pipeline file unreadable | [data source runbook](data-source-missing-or-stale.md) |
| `load` | invoice file missing, truncated or schema changed | [data source runbook](data-source-missing-or-stale.md) |
| `rules` | bad value in `audit_rules.yaml`, or an unexpected data shape | this runbook |
| `disputes` | `output/audit/disputes.db` locked, read-only or disk full | this runbook |
| `publish` | output folder not writable / disk full | this runbook |

## Resolution
1. **Config error (`ConfigError`, `KeyError: unknown check`)**: fix `audit_rules.yaml`; `python -m pytest tests/test_audit_rules.py` validates it.
2. **Disk full / not writable**: `df -h output logs`, run `scripts/cleanup.sh`, then check the volume mount (`docker inspect`).
3. **Database locked** (`sqlite3.OperationalError: database is locked`): make sure only one audit runs (the workflow uses a concurrency group; the container runs one scheduler). Then re-run.
4. **Code regression** (`git_commit` changed since the last good run): revert or fix forward, push, and let CI pass.
5. Re-run and confirm:
   ```bash
   scripts/run_audit.sh && scripts/healthcheck.sh     # expect exit 0 and "HEALTHY"
   ```
6. Close the alert issue with the root cause and the fix (see [incident reviews](../incidents/)).

## Escalation
| After | Escalate to |
|---|---|
| 1 h unresolved, or any data-loss risk to `disputes.db` | Engineering on-call owner of `payaudit` |
| Run cannot complete before the business day starts | Audit team lead (disputes will be raised late; SLA clocks start at detection) |
