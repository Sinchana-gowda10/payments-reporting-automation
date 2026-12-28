# INC-02: audit run exceeded the duration threshold (simulated)

| | |
|---|---|
| **Date** | 2026-12-28 |
| **Type** | Incident drill: fault injected on purpose (synthetic data, no customer impact) |
| **Severity** | P2: results correct but late; health degraded |
| **Detected by** | `scripts/healthcheck.sh` check `run_duration` → scheduled workflow alert |
| **Alert** | [Issue #3 "Audit alert 2026-12-28"](https://github.com/Sinchana-gowda10/payments-reporting-automation/issues/3), opened by `github-actions`, closed with resolution |
| **Runs** | slow [52284218603](https://github.com/Sinchana-gowda10/payments-reporting-automation/actions/runs/52284218603) · recovery [52284712976](https://github.com/Sinchana-gowda10/payments-reporting-automation/actions/runs/52284712976) |
| **Runbook** | [container healthcheck failing](../runbooks/container-healthcheck-failing.md) (run_duration row) |

## What happened
The upstream extract was slowed by 25 s (`PAYAUDIT_FAULT_DELAY_SECONDS=25`, the workflow's `incident-slow-run` mode). For the drill the duration threshold was 20 s (`HEALTH_MAX_DURATION_SECONDS=20`). This simulates a slow source database or a starved host. The run still **succeeded**, so a status-only check would have missed it.

## Timeline (UTC, from the workflow log)
| Time | Event |
|---|---|
| 11:20:50.26 | Fault injected (`incident drill: incident-slow-run`) |
| 11:20:50.66 | WARNING logged: `fault injection: upstream extract delayed by 25s` |
| 11:21:15.86 | Stage `extract` done in 25.20 s |
| 11:21:16.21 | Audit run SUCCESS in 25.56 s |
| 11:21:16.89 | Healthcheck `CHECK run_duration FAIL - duration 25560 ms (limit 20s)`: **detected 0.69 s after the run finished** |
| 11:21:20 | Issue #3 opened automatically (**alert 4.9 s after the run finished**) |
| 11:23:53 | Recovery run: extract 0.20 s, total 0.6 s; healthcheck HEALTHY |
| 11:25:28 | Issue #3 closed with resolution comment |

Local drill (Git Bash, same settings): run 28.66 s, healthcheck failed 37.51 s after the run started (about 4 s after it finished); recovery to HEALTHY in 13.24 s.

## Diagnosis output (`python -m payaudit diagnose`)
```
[1] P2 RUN_TOO_SLOW
  What failed : Run took 25.56s, above the 20s threshold
  Root cause  : Stage 'extract' took 25.20s (99% of the run) - upstream delay (fault-injection drill)
  Runbook     : docs/runbooks/container-healthcheck-failing.md
  Next steps  :
    - Compare stage timings with the run history (`output/audit/run_history.csv`)
    - Check source latency / DB host load; check container CPU and memory: `docker stats`
    - If the slowdown is expected (bigger volumes), raise HEALTH_MAX_DURATION_SECONDS with a change record
```
Per-stage timings in the run metadata pinpoint the stage. Rules, disputes and publish were unchanged (about 0.3 s together), so the code was ruled out and the source was blamed.

## Root cause
Upstream latency in the extract stage (injected).

## Fix
Removed the upstream delay and re-ran. The threshold was **not** raised: the slowdown was not expected growth.

## What went well / what to improve
- ✅ A slow-but-successful run was still caught, and the stage timings gave the root cause without reading code.
- ➕ Improvement: alert on the trend too (e.g. duration > 3× the 7-run median) so gradual degradation is seen before the hard threshold. Owner: audit engineering.
- ➕ Improvement: add a timeout around the extract so a hung source fails fast instead of blocking the scheduler.
