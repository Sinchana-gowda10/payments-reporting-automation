# Runbook: container healthcheck failing

| | |
|---|---|
| **Signal** | `docker compose ps` shows `unhealthy`; `scripts/healthcheck.sh` exits 1 or 2; scheduled workflow step "Healthcheck" failed |
| **Severity** | P2 (P1 if `last_run_status` is the failing check: see [failed audit run](failed-audit-run.md)) |
| **diagnose codes** | `RUN_TOO_SLOW`, `RUN_STALE`, `NO_RUN_METADATA` (+ whatever caused the failed run) |

The image's `HEALTHCHECK` runs `scripts/healthcheck.sh`, which reads `output/audit/latest_run.json` and the run log:

| Check | Fails when | Env threshold (default) |
|---|---|---|
| `last_run_status` | last run is not `SUCCESS` | – |
| `run_age` | last run finished too long ago (scheduler stopped) | `HEALTH_MAX_AGE_HOURS` (26) |
| `data_freshness` | source data lags the as-of date | `HEALTH_MAX_DATA_LAG_DAYS` (3) |
| `run_duration` | run took too long | `HEALTH_MAX_DURATION_SECONDS` (120) |
| `log_errors` | ERROR lines in the run log | `HEALTH_MAX_ERRORS` (0) |

Exit codes: `0` healthy, `1` unhealthy, `2` no run metadata (first start, or the output volume is not mounted).

## Symptoms
- Container status `unhealthy` (Docker keeps it running; `restart: unless-stopped` does not restart on unhealthy).
- `docker inspect --format '{{json .State.Health}}' <container>` shows the failing `CHECK ... FAIL` lines.

## Diagnosis
```bash
docker compose ps
docker inspect --format '{{range .State.Health.Log}}{{.ExitCode}} {{.Output}}{{end}}' "$(docker compose ps -q audit)" | tail -20
docker compose exec audit scripts/healthcheck.sh        # run it by hand: which CHECK fails?
docker compose run --rm audit diagnose                  # root cause + next steps
docker compose logs --tail 100 audit                    # scheduler loop output
docker stats --no-stream                                # CPU / memory starvation?
docker compose exec audit df -h /app/output /app/logs   # volume full?
```
Without Docker: `scripts/healthcheck.sh; echo $?` and `python -m payaudit diagnose`.

## Resolution
| Failing check | Likely cause | Fix |
|---|---|---|
| exit 2 / no metadata | first start (audit not finished yet) or volume not mounted | wait for start period (5 min); check `volumes:` in compose |
| `last_run_status` | the audit failed | follow [failed audit run](failed-audit-run.md) |
| `run_age` | scheduler loop died or container was paused | `docker compose restart audit`; check `AUDIT_INTERVAL_SECONDS` |
| `data_freshness` | upstream not refreshed | [data source runbook](data-source-missing-or-stale.md) |
| `run_duration` | slow source / starved container (`diagnose` names the slowest stage) | check source latency and `docker stats`; add CPU/memory; only raise `HEALTH_MAX_DURATION_SECONDS` with a recorded reason |
| `log_errors` | an error was logged | `grep -n '| ERROR' logs/audit_*.log` |

Confirm with `docker compose exec audit scripts/healthcheck.sh` (exit 0) and `docker compose ps` (`healthy` after the next interval).

## Escalation
| After | Escalate to |
|---|---|
| Unhealthy for 2 consecutive scheduled runs | Engineering on-call owner of `payaudit` |
| Host-level resource problem (disk, CPU) | Platform / infrastructure team |
