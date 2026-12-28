# Runbook: dispute SLA breach

| | |
|---|---|
| **Signal** | `sla.breached > 0` in `latest_run.json`; dashboard "SLA breaches" tile red; `python -m payaudit disputes sla-report --fail-on-breach` exits 1 |
| **Severity** | P3 per dispute; P2 if CRITICAL disputes breach or more than 10% of open disputes breach |
| **diagnose codes** | `SLA_BREACH`, `CRITICAL_DISPUTE_SPIKE` |

SLA clocks start when the dispute is raised. SLA by severity (from `audit_rules.yaml`): CRITICAL 24 h, HIGH 72 h, MEDIUM 120 h, LOW 240 h.

## Symptoms
- Open disputes (OPEN / ROUTED / IN_REVIEW) whose `sla_due_at` is in the past.
- One owner queue holds most of the breaches (backlog), or a single rule floods the queues (spike).

## Diagnosis
```bash
python -m payaudit disputes sla-report                  # breached / due in 24h / closed late, per owner
python -m payaudit disputes sla-report --json | python -m json.tool | head -40
python -m payaudit disputes list --state ROUTED --limit 100      # routed but nobody started review
python -m payaudit disputes list --severity CRITICAL
sqlite3 output/audit/disputes.db \
  "SELECT owner, severity, COUNT(*) FROM disputes WHERE state NOT IN ('RESOLVED','REJECTED')
     AND sla_due_at < strftime('%Y-%m-%dT%H:%M:%SZ','now') GROUP BY 1,2 ORDER BY 3 DESC;"
sqlite3 output/audit/disputes.db \
  "SELECT rule_id, vendor, COUNT(*), ROUND(SUM(value_at_risk),2) FROM disputes
     WHERE state NOT IN ('RESOLVED','REJECTED') GROUP BY 1,2 ORDER BY 4 DESC LIMIT 10;"
```

## Resolution
1. **Queue backlog**: the owner moves disputes to review and closes them:
   ```bash
   python -m payaudit disputes review <id> --actor <name> --note "picked up"
   python -m payaudit disputes resolve <id> --actor <name> --note "credit note CN-123 received"
   python -m payaudit disputes resolve <id> --reject --note "billed correctly: contract amendment A-7"
   ```
2. **Spike from one rule/vendor** (e.g. a price change not loaded into the rate card): confirm with the vendor. If the contract changed, update `contract.rates` in `audit_rules.yaml` (reviewed change), re-run, and reject the false disputes in bulk with one note referencing the change.
3. **Wrong routing** (too much in AUDITOR): review `routing.high_value_threshold` with the audit lead.
4. Confirm: `python -m payaudit disputes sla-report` shows the breached count falling; closures after the due time are reported as `closed_late`.

## Escalation
| Condition | Escalate to |
|---|---|
| CRITICAL dispute breached | Audit team lead, same day |
| Vendor queue: more than 10 breaches or more than $50k value at risk breached | Vendor manager → vendor account contact |
| Business-team queue backlog over 1 week | Business owner of the product line |
