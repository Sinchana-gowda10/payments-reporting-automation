# Changelog

All notable changes to this project. Dates are UTC. All data is synthetic.

## [2.0.0] - 2026-12-28

Turns the reporting pipeline into an operated **Payments & Invoice Audit Automation** service.
The v1 reporting pack (`run_report.py`) is unchanged and still produces the same outputs.

### Added
- **Invoice audit** (`payaudit/`): every raw transaction batch is audited as an invoice line against a contracted rate card.
  - Rules engine with 12 rules defined in `audit_rules.yaml` (id, description, severity, tolerance, owner). 7 rules reuse the existing v1 validation checks (TXN-01…09, REC-01). 5 are new: rate outside contract, overbilling, underbilling, currency mismatch, missing reference.
  - Synthetic invoice file `data/invoice_lines.csv` with an exactly counted set of invoice-only defects, added with its own seed so the v1 sources stay byte-for-byte unchanged.
- **Dispute workflow**: disputes raised automatically and routed by rule and amount to CARRIER/VENDOR, BUSINESS_TEAM or AUDITOR.
  - Lifecycle OPEN → ROUTED → IN_REVIEW → RESOLVED/REJECTED, with every transition timestamped in SQLite.
  - SLA due times per severity; idempotent re-runs.
- **CLI**: `python -m payaudit` with `audit`, `disputes list | review | resolve | sla-report`, `dashboard`, `diagnose`, `alert-check`, `generate-invoices`.
- **Linux automation** (`scripts/`, all with `set -euo pipefail`):
  - `run_audit.sh`: end-to-end run with timestamped, rotated logs.
  - `healthcheck.sh`: status, age, data freshness, duration and log errors; exit 0/1/2.
  - `cleanup.sh`: retention for logs and run artifacts.
  - `secret_scan.sh` and `entrypoint.sh`.
  - A `Makefile` with `setup`, `test`, `lint`, `audit`, `health`, `docker-build` and more.
- **Container**: multi-stage `Dockerfile` (python:3.12-slim, non-root uid 10001, `HEALTHCHECK` = `healthcheck.sh`) and `docker-compose.yml` (scheduler service with volumes).
- **CI/CD** (GitHub Actions):
  - `ci.yml`: ruff, shellcheck, secret scan, pytest with coverage, Docker build, containerised audit and healthcheck, compose service reaching `healthy`.
  - `scheduled-audit.yml`: daily cron and manual dispatch.
    - Carries dispute state between runs as an artifact, and never commits.
    - Opens or updates a GitHub Issue "Audit alert &lt;date&gt;" when the run or healthcheck fails, or when CRITICAL disputes exceed the threshold.
    - Publishes the ops dashboard to GitHub Pages and checks the live page with headless Playwright.
- **Ops dashboard**: one static HTML file with no external scripts. It shows last run status, duration, lines audited, disputes by rule/owner/state/severity, value at risk, SLA breaches and a run-history trend.
- **Diagnosis**: `diagnose` turns run metadata and logs into a structured incident summary (what failed, likely root cause, runbook, next steps) using deterministic rules. An optional LLM explanation runs only when `LLM_API_KEY`/`LLM_API_URL` are set, and is accepted only if every number, ID, error type and file name it mentions appears in the facts.
- **Runbooks** (`docs/runbooks/`): failed audit run, data source missing or stale, dispute SLA breach, container healthcheck failing.
- **Incident reviews** (`docs/incidents/`): corrupted source file and slow run.
- 67 new tests: rules, routing, state transitions, SLA, healthcheck exit codes via subprocess, cleanup retention, diagnose, LLM guardrail, dashboard, alerts, end-to-end audit.

### Changed
- `generate_data.py` also writes the invoice file.
- `run_report.py`, `src/config.py`, `src/validation.py`: import tidy-ups from the new lint configuration (no behaviour change).

## [1.0.0] - 2026-12-09

- Automated weekly/monthly/quarterly payments reporting pack: 27 validation and reconciliation checks with a FAIL gate, 16 KPIs, 12-sheet Excel report, HTML dashboard, 7-slide QBR deck, verified AI-drafted commentary, action tracker, run history, 51 tests.
