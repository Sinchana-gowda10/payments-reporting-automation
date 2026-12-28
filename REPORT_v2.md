# REPORT v2.0.0: Payments & Invoice Audit Automation

Measured facts only, collected on 2026-12-28 (UTC) from local runs (Windows 11, Python 3.12.10, Git Bash) and GitHub Actions (ubuntu-latest). All data is synthetic.

## 1. Tests and coverage
| | Before (v1.0.0, `265b31c`) | After (v2.0.0) |
|---|---|---|
| pytest tests | **51 passed** | **118 passed** (51 v1 + 67 new), 0 failed |
| Line coverage | 96% (`src`, `run_report`) | **94%** (`src`, `payaudit`, `run_report`: 2,609 statements); `payaudit` alone 89.6% (781 / 872) |
| Lint | – | ruff: all checks passed; shellcheck: 0 findings on 6 scripts |

All v1 tests still pass and the v1 outputs are unchanged. The invoice file is generated with its own seed, and `cmp` confirmed the regenerated file is byte-identical.

## 2. CI/CD
| Run | Workflow | Commit | Result |
|---|---|---|---|
| [52281987477](https://github.com/Sinchana-gowda10/payments-reporting-automation/actions/runs/52281987477) | CI | `1dc14b6` | ✅ success (5/5 jobs) |
| [52282988988](https://github.com/Sinchana-gowda10/payments-reporting-automation/actions/runs/52282988988) | CI | `f553289` | ✅ success |
| [52285750038](https://github.com/Sinchana-gowda10/payments-reporting-automation/actions/runs/52285750038) | CI | `ea17687` | ✅ success: lint, shellcheck, secret scan, tests (118 passed, 94%), Docker |

**Docker** (built only in CI; Docker is not installed on the development laptop):
- Image builds successfully: **93 MB** (98,443,584 bytes), multi-stage python:3.12-slim, runtime **uid 10001 (non-root)**.
- The audit ran inside the container: 50,097 lines, 168 disputes, SUCCESS.
- The healthcheck inside the container: HEALTHY (5/5 checks OK).
- The compose service reached Docker health status `healthy` on attempt 2 (about 10 s after start).

**Scheduled runs** (`scheduled-audit.yml`; cron `30 5 * * *` registered, workflow active):

| Run | Mode | Result |
|---|---|---|
| [52282046245](https://github.com/Sinchana-gowda10/payments-reporting-automation/actions/runs/52282046245) | normal | ✅ audit, Pages deploy and live check passed |
| [52282470597](https://github.com/Sinchana-gowda10/payments-reporting-automation/actions/runs/52282470597) | forced-alert | ✅ ran, but **no issue opened**: bug found (see §4), fixed in `f553289` |
| [52282992678](https://github.com/Sinchana-gowda10/payments-reporting-automation/actions/runs/52282992678) | forced-alert | ✅ issue #1 opened |
| [52283438534](https://github.com/Sinchana-gowda10/payments-reporting-automation/actions/runs/52283438534) | incident-corrupt-source | ❌ failed by design → issue #2 |
| [52283828801](https://github.com/Sinchana-gowda10/payments-reporting-automation/actions/runs/52283828801) | normal (recovery) | ✅ |
| [52284218603](https://github.com/Sinchana-gowda10/payments-reporting-automation/actions/runs/52284218603) | incident-slow-run | ❌ failed by design → issue #3 |
| [52284712976](https://github.com/Sinchana-gowda10/payments-reporting-automation/actions/runs/52284712976) | normal (recovery) | ✅ |

Proof of the scheduled pipeline comes from these 7 `workflow_dispatch` runs of the same workflow file. The **cron trigger itself has not fired yet**: the workflow landed on `main` at about 11:07 UTC on 2026-12-28, and the first cron run is due 2026-12-29 05:30 UTC. State carried between runs as an artifact: every run after the first reported `0 new` disputes (idempotent). The workflows never commit to the repository.

## 3. Audit results (latest run, identical locally, in the container and in CI)
- **Rules**: 12 (7 reuse v1 checks TXN-01/02/03/04/05/06/07/08/09 and REC-01; 5 new)
- **Lines audited**: **50,097**
- **Disputes**: **168**: CARRIER/VENDOR **68**, AUDITOR **62**, BUSINESS_TEAM **38**
- **By severity**: CRITICAL 20, HIGH 63, MEDIUM 55, LOW 30
- **Value at risk**: **$1,423,005.62**
- **SLA breaches**: **0** at run time (20 CRITICAL due within 24 h). What-if via `disputes sla-report --now 2026-12-31T23:00:00Z`: 83 breaches ($1,106,103.02): AUDITOR 27, CARRIER/VENDOR 56
- **Run time**: 0.6 s audit on the CI runner (stages: extract 0.20 s, load 0.10 s, rules 0.27 s, disputes 0.01 s); 3.8 s locally on Windows

| Rule | Hits | Disputes | Value at risk |
|---|---:|---:|---:|
| AUD-01 Negative or zero billing (TXN-05) | 20 | 20 | $106,168.95 |
| AUD-02 Duplicate invoice line (TXN-01 + injected) | 37 | 37 | $109,609.44 |
| AUD-03 Rate outside contract | 20 | 20 | $3,649.29 |
| AUD-04 Overbilling beyond tolerance | 33 | 5 | $771,122.88 |
| AUD-05 Fee outlier (TXN-09) | 5 | 0 | $0.00 |
| AUD-06 Currency mismatch | 15 | 15 | $76,432.84 |
| AUD-07 Underbilling beyond tolerance | 12 | 0 | $0.00 |
| AUD-08 Incomplete invoice line (TXN-02/03/04) | 25 | 25 | $87,487.24 |
| AUD-09 Unknown customer (TXN-08) | 10 | 10 | $40,741.60 |
| AUD-10 Invalid service date (TXN-06/07) | 5 | 5 | $12,296.08 |
| AUD-11 Missing reference | 30 | 30 | $99,944.84 |
| AUD-12 Billed vs ledger variance (REC-01) | 1 | 1 | $115,552.46 |

A line that fails several rules raises one dispute under the most severe rule, so "hits" can exceed "disputes" (e.g. the 5 outliers are disputed as AUD-04). Every injected defect is found exactly: 30 missing references, 15 currency mismatches, 20 off-contract rates and 12 + 25 duplicates.

## 4. Alerts
| Issue | Raised by | Cause | Resolution |
|---|---|---|---|
| [#1](https://github.com/Sinchana-gowda10/payments-reporting-automation/issues/1) | `github-actions` (GITHUB_TOKEN) | forced-alert drill | Closed with a resolution comment: drill, no service impact |
| [#2](https://github.com/Sinchana-gowda10/payments-reporting-automation/issues/2) | `github-actions` | INC-01 corrupted source | Closed after recovery run 52283828801 (HEALTHY) |
| [#3](https://github.com/Sinchana-gowda10/payments-reporting-automation/issues/3) | `github-actions` | INC-02 slow run | Closed after recovery run 52284712976 (HEALTHY) |

The first forced-alert run (52282470597) opened no issue. It restored the previous state, so no CRITICAL dispute was *new*, and the alert compared new CRITICAL disputes (0) against the threshold (0). Fix `f553289`: forced-alert mode always alerts, while normal runs still alert only on *new* CRITICAL disputes. A test covers both.

## 5. Live dashboard
- URL: **<https://sinchana-gowda10.github.io/payments-reporting-automation/>**
- Playwright (headless Chromium) in the scheduled workflow, after each deploy: HTTP 200, title "Invoice Audit Ops Dashboard", 8 KPI tiles, 7 SVG charts, owner filter works (19 rows after filtering), **0 JavaScript errors** (0 console errors, 0 page errors), last run status SUCCESS.
- The same check, run from the development laptop against the live URL: `ok: true`, HTTP 200, **0 JS errors**.

## 6. Incidents simulated
| | INC-01 corrupted invoice source | INC-02 slow run |
|---|---|---|
| Fault | file truncated to 4,000 bytes, `billed_amount` renamed | 25 s upstream delay vs a 20 s duration threshold |
| Detection (CI) | healthcheck UNHEALTHY **1.35 s** after injection | healthcheck failed **0.69 s** after the run finished |
| Alert (CI) | issue #2 about **4 s** after injection | issue #3 **4.9 s** after the run finished |
| Detection (local, Git Bash) | 12.42 s from injection (incl. full run script) | 37.51 s from run start (run took 28.66 s) |
| `diagnose` output | P1 `DATA_SOURCE_CORRUPT`, `SourceSchemaError` in stage `load` → data-source runbook | P2 `RUN_TOO_SLOW`, stage `extract` 25.20 s = 99% of run → healthcheck runbook |
| Fix | re-delivered file (byte-identical to last good), re-run | removed the delay, re-run; threshold not raised |
| Recovery (local) | HEALTHY in 18.86 s, 0 duplicate disputes | HEALTHY in 13.24 s |
| Review | [INC-01](docs/incidents/INC-01-corrupted-invoice-source.md) | [INC-02](docs/incidents/INC-02-slow-audit-run.md) |

## 7. LLM path
**Did not run (no).** No `LLM_API_KEY` / `LLM_API_URL` was set locally or in CI, so every `diagnose` call reported `LLM explanation: no` and skipped cleanly. The guardrail is covered by unit tests with an injected fake model reply only: a grounded reply is accepted, and a reply citing an invented number, file or rule ID is rejected.

## 8. Release, history and hygiene
- **Release**: <https://github.com/Sinchana-gowda10/payments-reporting-automation/releases/tag/v2.0.0> (tag `v2.0.0`, notes from CHANGELOG [2.0.0])
- **Commits**: 10 new commits on `main` for v2.0.0 (this report is the 10th); 25 in total. CI fixes were iterated on a temporary branch that was deleted, so it is not in `main`'s history.
- **Contributors API** (`/repos/.../contributors`): only **Sinchana-gowda10** (24 contributions before this commit).
- **Identity**: all commits authored and committed by `Sinchana H M <sinchanagowda2016@gmail.com>` using repo-local git config; global config unchanged.
- **Attribution check**:
  - 0 `Co-Authored-By` trailers, and 0 AI-tool/vendor names or "generated with" text, in any v2 commit message.
  - The only added lines matching such names are the required `.claude/` ignore entries.
  - The v1 references to the commentary feature's LLM provider (README, config, requirements, `src/commentary.py`) pre-date v2 and were left unchanged.
- **Secret scan**: `scripts/secret_scan.sh` (AKIA keys, aws_secret_access_key, PRIVATE KEY, password=, token=) ran before every push. **Clean**: 94 tracked files plus the full history in CI. One known false positive is allow-listed: SQLAlchemy's `hide_password=True` keyword.

## Facts for resume
- Built an invoice-audit rules engine (12 YAML rules) that audits 50,097 billing lines in 0.6 s and raised 168 disputes worth $1,423,005.62, routed to 3 owner queues with SLA tracking.
- Automated operations with Bash (set -euo pipefail, shellcheck-clean): rotated-log runs, a 5-check healthcheck with exit codes, retention cleanup and a secret scan before every push.
- Containerised the service (multi-stage, non-root, 93 MB) with a Docker HEALTHCHECK; CI builds it, runs the audit inside it and confirms the compose service reaches healthy.
- Delivered GitHub Actions CI/CD (lint, 118 tests at 94% coverage, Docker) and a daily scheduled audit that publishes a live dashboard verified headless with 0 JavaScript errors.
- Implemented automatic alerting: failed runs and threshold breaches open GitHub Issues within about 5 s; 3 alerts (1 drill, 2 incidents) were raised and closed with resolution notes.
- Ran 2 incident drills end to end (detection in 1.35 s and 0.69 s, rule-based root-cause diagnosis mapped to 4 runbooks) and wrote post-incident reviews.
