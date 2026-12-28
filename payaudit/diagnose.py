"""`diagnose`: deterministic incident summary from the latest run metadata and log.

Each signal below is a rule: condition on run metadata / log lines -> likely root cause,
matching runbook and next steps.  The output is structured JSON (for the alert artifact)
and a text rendering for the on-call engineer.  An optional LLM explanation is added only
when configured and only if it passes fact validation (payaudit/llm.py).
"""
from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path

from payaudit import llm
from payaudit.config import AuditPaths, health_thresholds, load_audit_config
from payaudit.disputes import parse_iso
from payaudit.runner import read_meta

RUNBOOKS = {
    "failed": "docs/runbooks/failed-audit-run.md",
    "data": "docs/runbooks/data-source-missing-or-stale.md",
    "sla": "docs/runbooks/dispute-sla-breach.md",
    "health": "docs/runbooks/container-healthcheck-failing.md",
}
CORRUPT_ERRORS = {"SourceSchemaError", "ParserError", "EmptyDataError", "UnicodeDecodeError", "KeyError"}
MISSING_ERRORS = {"FileNotFoundError"}
DB_ERRORS = {"OperationalError", "ProgrammingError"}
LOG_LINE = re.compile(r"\|\s*(ERROR|WARNING|CRITICAL)\s*\|")


def latest_log(paths: AuditPaths, meta: dict | None, explicit: str | None = None) -> Path | None:
    if explicit:
        return Path(explicit)
    if meta and meta.get("log_file") and Path(meta["log_file"]).exists():
        return Path(meta["log_file"])
    logs = sorted(paths.log_dir.glob("audit_*.log"), key=lambda p: p.stat().st_mtime)
    return logs[-1] if logs else None


def _finding(code, severity, what, cause, runbook, steps, evidence):
    return {"code": code, "severity": severity, "what_failed": what, "likely_root_cause": cause,
            "runbook": RUNBOOKS[runbook], "next_steps": steps, "evidence": evidence}


def diagnose(paths: AuditPaths, log_file: str | None = None, now: datetime | None = None,
             use_llm: bool = True, llm_call=None) -> dict:
    now = now or datetime.now(UTC)
    th = health_thresholds()
    meta = read_meta(paths)
    log_path = latest_log(paths, meta, log_file)
    has_log = bool(log_path and log_path.exists())
    lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines() if has_log else []
    flagged = [ln for ln in lines if LOG_LINE.search(ln)]
    errors = [ln for ln in flagged if "| ERROR" in ln or "| CRITICAL" in ln]
    findings = []

    if not meta:
        findings.append(_finding(
            "NO_RUN_METADATA", "P1", "No audit run metadata (output/audit/latest_run.json)",
            "The audit has never completed in this environment, or the output volume is not mounted",
            "failed", ["Check the scheduler / container is running: `docker compose ps`",
                       "Run once by hand: `scripts/run_audit.sh`", "Confirm PAYAUDIT_OUTPUT_DIR points at the volume"],
            {"latest_run": str(paths.latest_run), "exists": paths.latest_run.exists()}))
    else:
        etype, stage = meta.get("error_type") or "", meta.get("failed_stage") or ""
        ev = {k: meta.get(k) for k in ["run_id", "status", "failed_stage", "error_type", "error_message",
                                       "invoice_source", "duration_seconds"] if meta.get(k) is not None}
        if meta.get("status") == "FAILED":
            if etype in MISSING_ERRORS:
                findings.append(_finding(
                    "DATA_SOURCE_MISSING", "P1", f"Audit run failed in stage '{stage}': source file not found",
                    "An upstream extract did not land (file missing or wrong path)", "data",
                    ["`ls -l data/` and compare with paths in audit_rules.yaml / config.yaml",
                     "Re-deliver the file, or regenerate the synthetic sources: `python generate_data.py`",
                     "Re-run `scripts/run_audit.sh` and `scripts/healthcheck.sh`"], ev))
            elif etype in CORRUPT_ERRORS:
                findings.append(_finding(
                    "DATA_SOURCE_CORRUPT", "P1", f"Audit run failed in stage '{stage}': source file unreadable",
                    "Invoice/source file is corrupted, truncated or its schema changed upstream", "data",
                    ["Inspect the header and row count: `head -1 data/invoice_lines.csv; wc -l data/invoice_lines.csv`",
                     "Restore the last good file or regenerate it: `python -m payaudit generate-invoices`",
                     "If the upstream schema changed on purpose, update INVOICE_COLUMNS and the tests together",
                     "Re-run `scripts/run_audit.sh` and `scripts/healthcheck.sh`"], ev))
            elif etype in DB_ERRORS:
                findings.append(_finding(
                    "DATABASE_UNAVAILABLE", "P1", f"Audit run failed in stage '{stage}': database query failed",
                    "Payments database missing tables (not initialised) or unreachable", "data",
                    ["Check DB_URL / data/payments.db exists and has tables: "
                     "`sqlite3 data/payments.db '.tables'`", "Re-load the sources: `python generate_data.py`"], ev))
            else:
                findings.append(_finding(
                    "AUDIT_RUN_FAILED", "P1", f"Audit run failed in stage '{stage}' with {etype}",
                    "Unexpected application error - see the traceback in the log", "failed",
                    ["Read the log around the ERROR line: `grep -n -A20 ERROR <log>`",
                     "Reproduce locally with the same commit and as-of date", "Escalate to the code owner"], ev))

        dur = float(meta.get("duration_seconds") or 0)
        if dur > th["max_duration_seconds"]:
            timings = meta.get("stage_timings") or {}
            slow = max(timings, key=timings.get) if timings else "unknown"
            share = 100 * timings.get(slow, 0) / dur if dur else 0
            injected = any("fault injection" in ln for ln in flagged)
            findings.append(_finding(
                "RUN_TOO_SLOW", "P2", f"Run took {dur:.2f}s, above the {th['max_duration_seconds']:.0f}s threshold",
                f"Stage '{slow}' took {timings.get(slow, 0):.2f}s ({share:.0f}% of the run)"
                + (" - upstream delay (fault-injection drill)" if injected else
                   " - slow upstream source or resource starvation"), "health",
                ["Compare stage timings with the run history (`output/audit/run_history.csv`)",
                 "Check source latency / DB host load; check container CPU and memory: `docker stats`",
                 "If the slowdown is expected (bigger volumes), raise HEALTH_MAX_DURATION_SECONDS "
                 "with a change record"],
                {"duration_seconds": dur, "stage_timings": timings, "slowest_stage": slow,
                 "threshold_seconds": th["max_duration_seconds"]}))

        finished = meta.get("finished_at")
        if finished:
            age_h = (now - parse_iso(finished)).total_seconds() / 3600
            if age_h > th["max_age_hours"]:
                findings.append(_finding(
                    "RUN_STALE", "P2", f"Last run finished {age_h:.1f}h ago (limit {th['max_age_hours']:.0f}h)",
                    "Scheduler stopped: cron / workflow disabled or container not running", "health",
                    ["`docker compose ps` / check the scheduled workflow is enabled",
                     "Start a run now: `scripts/run_audit.sh`"],
                    {"finished_at": finished, "age_hours": round(age_h, 1)}))

        lag = meta.get("data_lag_days")
        if lag is not None and float(lag) > th["max_data_lag_days"]:
            findings.append(_finding(
                "DATA_STALE", "P2", f"Source data is {lag} day(s) behind the as-of date",
                "Upstream extract has not been refreshed", "data",
                ["Check when the source was last loaded: `ls -l --time-style=long-iso data/`",
                 "Chase the upstream owner; re-run once the extract lands"],
                {"data_latest_date": meta.get("data_latest_date"), "as_of": meta.get("as_of"), "lag_days": lag}))

        sla = meta.get("sla") or {}
        if sla.get("breached"):
            findings.append(_finding(
                "SLA_BREACH", "P3", f"{sla['breached']} open dispute(s) past their SLA due time",
                "Owner queue backlog: disputes not moved to IN_REVIEW / resolved in time", "sla",
                ["`python -m payaudit disputes sla-report`", "`python -m payaudit disputes list --state ROUTED`",
                 "Escalate per the runbook's queue table"], {"sla": sla}))

        threshold = load_audit_config()["alerts"]["critical_disputes_threshold"]
        crit = int(meta.get("critical_new") or 0)
        if crit > threshold:
            findings.append(_finding(
                "CRITICAL_DISPUTE_SPIKE", "P2", f"{crit} new CRITICAL disputes (threshold {threshold})",
                "A billing defect affecting many lines (e.g. pricing change or a bad upstream batch)", "sla",
                ["`python -m payaudit disputes list --severity CRITICAL`", "Group by vendor/product to find the batch"],
                {"critical_new": crit, "threshold": threshold}))

    if errors and not any(f["code"].startswith(("DATA_", "AUDIT_RUN", "DATABASE")) for f in findings):
        findings.append(_finding(
            "LOG_ERRORS", "P2", f"{len(errors)} ERROR line(s) in the latest log",
            "An error was logged even though the run did not fail", "failed",
            ["Inspect: `grep -n ERROR <log>`"], {"error_lines": errors[:5]}))

    order = {"P1": 0, "P2": 1, "P3": 2}
    findings.sort(key=lambda f: order[f["severity"]])
    report = {
        "generated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "status": "INCIDENT" if findings else "OK",
        "run_id": (meta or {}).get("run_id"),
        "log_file": str(log_path) if log_path else None,
        "primary": findings[0] if findings else None,
        "findings": findings,
        "log_excerpt": flagged[-10:],
        "thresholds": th,
    }
    if use_llm and findings:
        report["llm"] = llm.explain({k: report[k] for k in ["status", "run_id", "findings", "log_excerpt"]},
                                    call=llm_call)
    else:
        report["llm"] = {"executed": False, "validated": False, "text": "",
                         "reason": "not requested" if not use_llm else "no incident - nothing to explain"}
    return report


def render_text(report: dict) -> str:
    out = [f"DIAGNOSIS {report['status']} | run {report['run_id']} | {report['generated_at']}",
           f"log: {report['log_file']}"]
    if not report["findings"]:
        out.append("No incident signals: last run healthy.")
    for i, f in enumerate(report["findings"], 1):
        out += ["", f"[{i}] {f['severity']} {f['code']}", f"  What failed : {f['what_failed']}",
                f"  Root cause  : {f['likely_root_cause']}", f"  Runbook     : {f['runbook']}", "  Next steps  :"]
        out += [f"    - {s}" for s in f["next_steps"]]
    if report["log_excerpt"]:
        out += ["", "Log excerpt (WARNING/ERROR):"] + [f"  {ln}" for ln in report["log_excerpt"][-5:]]
    llm_part = report.get("llm", {})
    out += ["", f"LLM explanation: {'yes' if llm_part.get('validated') else 'no'} ({llm_part.get('reason')})"]
    if llm_part.get("validated"):
        out.append(llm_part["text"])
    return "\n".join(out)
