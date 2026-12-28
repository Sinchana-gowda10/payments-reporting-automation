# INC-01: corrupted invoice source (simulated)

| | |
|---|---|
| **Date** | 2026-12-28 |
| **Type** | Incident drill: fault injected on purpose (synthetic data, no customer impact) |
| **Severity** | P1: audit run failed, no disputes raised for the day |
| **Detected by** | `scripts/healthcheck.sh` → scheduled workflow alert |
| **Alert** | [Issue #2 "Audit alert 2026-12-28"](https://github.com/Sinchana-gowda10/payments-reporting-automation/issues/2), opened by `github-actions`, closed with resolution |
| **Runs** | failing [52283438534](https://github.com/Sinchana-gowda10/payments-reporting-automation/actions/runs/52283438534) · recovery [52283828801](https://github.com/Sinchana-gowda10/payments-reporting-automation/actions/runs/52283828801) |
| **Runbook** | [data source missing, corrupted or stale](../runbooks/data-source-missing-or-stale.md) |

## What happened
The upstream invoice extract arrived **truncated (4,000 bytes, 27 lines instead of 50,098) and with a renamed column** (`billed_amount` → `amount_billed`). This simulates a partial transfer combined with an unannounced schema change. The workflow's `incident-corrupt-source` mode injected it.

## Timeline (UTC, from the workflow log)
| Time | Event |
|---|---|
| 11:16:05.07 | Fault injected (`incident drill: incident-corrupt-source`) |
| 11:16:05.75 | Audit run FAILED in stage `load`: `SourceSchemaError: invoice source invoice_lines.csv missing column(s): billed_amount` (0.23 s run) |
| 11:16:06.42 | Healthcheck UNHEALTHY (3 checks failed: `last_run_status`, `data_freshness`, `log_errors`): **detected 1.35 s after injection** |
| 11:16:09 | Issue #2 opened automatically (**alert about 4 s after injection**) |
| 11:18:30 | Recovery run: SUCCESS, 50,097 lines audited, 168 disputes (0 new) |
| 11:18:31 | Healthcheck HEALTHY |
| 11:20:19 | Issue #2 closed with resolution comment |

The same drill run locally in Git Bash (Windows) took 12.42 s from injection to the healthcheck failing, including the full run script, and 18.86 s from fix to HEALTHY.

## Diagnosis output (`python -m payaudit diagnose`)
```
DIAGNOSIS INCIDENT | run audit_20261228T110344Z
[1] P1 DATA_SOURCE_CORRUPT
  What failed : Audit run failed in stage 'load': source file unreadable
  Root cause  : Invoice/source file is corrupted, truncated or its schema changed upstream
  Runbook     : docs/runbooks/data-source-missing-or-stale.md
  Next steps  :
    - Inspect the header and row count: `head -1 data/invoice_lines.csv; wc -l data/invoice_lines.csv`
    - Restore the last good file or regenerate it: `python -m payaudit generate-invoices`
    - If the upstream schema changed on purpose, update INVOICE_COLUMNS and the tests together
    - Re-run `scripts/run_audit.sh` and `scripts/healthcheck.sh`
LLM explanation: no (not requested)
```
The runbook commands confirmed it: column 14 of the header was `amount_billed`, `wc -l` showed 27 lines, and `tail -c` showed the last row cut off mid-field.

## Root cause
Upstream delivered a partial file with a changed header. The control worked as designed: the strict loader rejected the file before any rule ran, so **no wrong disputes were raised from partial data**.

## Fix
Re-delivered the source (regenerated; locally `cmp` confirmed it is byte-identical to the last good file) and re-ran. Disputes are keyed on rule + line, so the recovery run raised **0 duplicate disputes**.

## What went well / what to improve
- ✅ Failure was loud and specific (error type, stage, missing column) and mapped to the right runbook automatically.
- ✅ Idempotent re-run: recovery is a plain re-run.
- ➕ Improvement: add a row-count expectation per delivery (compare with the previous `lines_audited`), so a truncated file **with** a valid header is also caught before audit. Owner: audit engineering.
