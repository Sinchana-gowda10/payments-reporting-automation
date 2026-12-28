# Runbook: data source missing, corrupted or stale

| | |
|---|---|
| **Signal** | run FAILED in stage `extract`/`load` with `FileNotFoundError`, `SourceSchemaError`, `ParserError` or `OperationalError`; or healthcheck `CHECK data_freshness FAIL` |
| **Severity** | P1 when the run fails, P2 when the data is only stale |
| **diagnose codes** | `DATA_SOURCE_MISSING`, `DATA_SOURCE_CORRUPT`, `DATABASE_UNAVAILABLE`, `DATA_STALE` |

## Symptoms
- `latest_run.json` shows `"status": "FAILED"`, `"failed_stage": "load"` (invoice file) or `"extract"` (database, pipeline CSV, finance Excel).
- `error_message` names the file and the problem, e.g. `invoice source invoice_lines.csv missing column(s): billed_amount`.
- Stale data only: the run succeeds, but `data_lag_days` is above `HEALTH_MAX_DATA_LAG_DAYS` (default 3) and the dashboard's "Data freshness" tile shows the lag.

## Diagnosis
```bash
python -m payaudit diagnose
ls -l --time-style=long-iso data/                       # are all sources there, and when did they land?
head -1 data/invoice_lines.csv                          # header must match payaudit/invoices.py INVOICE_COLUMNS
wc -l data/invoice_lines.csv                            # truncated file? compare with the last good run's lines_audited
tail -c 300 data/invoice_lines.csv                      # cut off mid-row?
file data/invoice_lines.csv                             # encoding / binary garbage
sqlite3 data/payments.db '.tables'                      # database initialised? (or check DB_URL for MySQL)
python -c "import json;m=json.load(open('output/audit/latest_run.json'));print(m.get('data_latest_date'), m.get('as_of'), m.get('data_lag_days'))"
```

## Resolution
| Root cause | Fix |
|---|---|
| File missing | Ask the upstream owner to re-deliver; for the synthetic demo: `python generate_data.py` |
| Truncated / corrupted file | Restore the last good file (or `python -m payaudit generate-invoices`); never edit rows by hand |
| Schema changed on purpose | Update `INVOICE_COLUMNS` and the loader together with tests in one reviewed change, then re-run |
| Database tables missing | `python generate_data.py` (demo) or restore the database / fix `DB_URL` |
| Stale data | Chase the upstream extract; re-run once it lands. If an as-of date was wrong, re-run with `--as-of` |

Then re-run and confirm:
```bash
scripts/run_audit.sh && scripts/healthcheck.sh          # expect "HEALTHY", exit 0
```
The loader **never audits a partial file**: a truncated or re-headed file fails the run, so no wrong disputes are raised. A re-run after the fix is idempotent, so disputes already raised are not duplicated.

## Escalation
| After | Escalate to |
|---|---|
| Upstream file not re-delivered within 2 h | Data owner of the source system (billing / payments platform) |
| Schema change without notice | Data owner and the audit team lead: change control was skipped |
| Stale for more than 1 business day | Audit team lead: SLA clocks for new disputes cannot start |
