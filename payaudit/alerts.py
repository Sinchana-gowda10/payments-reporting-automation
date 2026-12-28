"""Alert decision for scheduled runs.

An alert is raised when the healthcheck failed, the run failed, or the run raised more new
CRITICAL disputes than the threshold (new ones only, so a known backlog does not re-alert daily;
the backlog is covered by the SLA report).  Mode "forced-alert" always alerts: it is the drill
that proves the alert path end to end.  The markdown body is what the scheduled workflow
posts as the GitHub Issue "Audit alert <date>".
"""
from __future__ import annotations

from datetime import UTC, datetime

from payaudit.config import AuditPaths
from payaudit.runner import read_meta


def alert_decision(paths: AuditPaths, threshold: int, health_exit_code: int = 0, mode: str = "scheduled") -> dict:
    meta = read_meta(paths) or {}
    status = meta.get("status", "NO RUN")
    critical = int(meta.get("critical_new", 0) or 0)
    sla = meta.get("sla", {}) or {}
    reasons = []
    if health_exit_code != 0:
        reasons.append(f"healthcheck failed (exit code {health_exit_code})")
    if status != "SUCCESS":
        reasons.append(f"audit run status {status}" + (f" in stage {meta['failed_stage']}" if meta.get("failed_stage")
                                                         else ""))
    if critical > threshold:
        reasons.append(f"{critical} new CRITICAL disputes > threshold {threshold}")
    if mode == "forced-alert":
        reasons.append(f"forced-alert drill ({int(meta.get('critical_in_run', 0) or 0)} CRITICAL disputes open "
                       f"in this run, threshold overridden to {threshold})")

    def row(metric, value, limit, breached):
        return f"| {metric} | {value} | {limit} | {'**BREACH**' if breached else 'ok'} |"

    rows = [
        row("Run status", status, "SUCCESS", status != "SUCCESS"),
        row("Healthcheck exit code", health_exit_code, "0", health_exit_code != 0),
        row("New CRITICAL disputes", critical, f"<= {threshold}", critical > threshold),
        row("CRITICAL disputes in run (incl. known)", meta.get("critical_in_run", "–"), "–", False),
        row("Disputes in run", meta.get("disputes_in_run", "–"), "–", False),
        row("Value at risk", f"${float(meta.get('value_at_risk', 0) or 0):,.2f}", "–", False),
        row("SLA breaches (open, past due)", sla.get("breached", "–"), "–", bool(sla.get("breached"))),
        row("Run duration (s)", meta.get("duration_seconds", "–"), "–", False),
        row("Lines audited", f"{int(meta.get('lines_audited', 0) or 0):,}", "–", False),
    ]
    date = datetime.now(UTC).strftime("%Y-%m-%d")
    md = "\n".join([
        f"**Mode:** {mode} · **Run:** `{meta.get('run_id', 'n/a')}` · **Commit:** `{meta.get('git_commit', 'n/a')}`",
        "",
        "**Why this alert was raised:** " + ("; ".join(reasons) if reasons else "no breach"),
        "",
        "| Metric | Value | Threshold | Status |",
        "|---|---|---|---|",
        *rows,
        "",
        f"Error: `{meta.get('error_type')}: {meta.get('error_message')}`" if meta.get("error_type") else "",
        "Next steps: run `python -m payaudit diagnose` (diagnose.json is in the `audit-reports` artifact) "
        "and follow the "
        "matching runbook in `docs/runbooks/`.",
    ])
    return {"alert": bool(reasons), "title": f"Audit alert {date}", "reasons": reasons, "mode": mode,
            "threshold": threshold, "critical_new": critical, "status": status, "markdown": md}
