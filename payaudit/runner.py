"""One audit run, end to end, with operational metadata.

    extract -> validate (v1 checks + reconciliation) -> load invoices -> rules -> disputes -> publish

Every run, successful or not, writes output/audit/latest_run.json and appends a row to
output/audit/run_history.csv: status, duration, per-stage timings, failing stage and error.
The healthcheck, the dashboard, `diagnose` and the alerting step all read those two files.
"""
from __future__ import annotations

import csv
import json
import logging
import os
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

import pandas as pd

from payaudit.config import AuditPaths, audit_paths, load_audit_config
from payaudit.disputes import CLOSED, DisputeStore, iso, sla_report, utcnow
from payaudit.invoices import expected_amount, load_invoice_lines
from payaudit.rules import AuditContext, AuditResult, evaluate
from src.config import load_config
from src.db import get_engine
from src.extract import extract_raw
from src.run_logger import git_commit_hash
from src.transform import build_reporting_model
from src.validation import ValidationOutcome, reconcile, run_quality_checks

log = logging.getLogger("payaudit")

HISTORY_FIELDS = ["run_id", "started_at", "status", "duration_seconds", "lines_audited", "disputes_in_run",
                  "disputes_new", "critical_new", "value_at_risk", "sla_breached", "open_disputes",
                  "failed_stage", "error_type", "git_commit"]


def audit_frames(raw: dict[str, pd.DataFrame], lines: pd.DataFrame, cfg: dict, acfg: dict,
                 as_of: pd.Timestamp) -> tuple[AuditResult, ValidationOutcome, pd.Timestamp | None]:
    """Pure core of the audit (no files): v1 validation feeds the rules engine."""
    v = run_quality_checks(raw, cfg)
    model = build_reporting_model(v.clean)
    ledger_rule = next((r for r in acfg["rules"] if r["check"] == "ledger_reconciliation"), None)
    warn = ledger_rule["tolerance"]["pct"] if ledger_rule else cfg["validation"]["reconciliation_warn_pct"]
    rec, _ = reconcile(model["cube"], as_of, warn, cfg["validation"]["reconciliation_fail_pct"])
    reasons: dict[str, set[str]] = {}
    q = v.quarantine
    if not q.empty and "txn_id" in q.columns:
        for t, r in zip(q.loc[q["source"] == "transactions", "txn_id"], q.loc[q["source"] == "transactions", "reason"]):
            reasons.setdefault(str(t), set()).update(x.strip() for x in str(r).split(";"))
    outliers = set(v.outliers["txn_id"].astype(str)) if not v.outliers.empty else set()
    ctx = AuditContext(acfg=acfg, expected=expected_amount(lines, acfg), quarantine_reasons=reasons,
                       outlier_txn_ids=outliers, reconciliation=rec)
    latest = model["txn"]["txn_date"].max() if not model["txn"].empty else None
    return evaluate(lines, ctx), v, latest


class _Stages:
    """Times each stage and remembers which one was running when something failed."""
    def __init__(self):
        self.timings: dict[str, float] = {}
        self.current: str | None = None

    def run(self, name: str, fn: Callable):
        self.current = name
        t = time.perf_counter()
        result = fn()
        self.timings[name] = round(time.perf_counter() - t, 3)
        log.info("stage %-10s done in %.2fs", name, self.timings[name])
        return result


def _fault_delay() -> None:
    """Fault injection for incident drills: PAYAUDIT_FAULT_DELAY_SECONDS simulates a slow upstream."""
    delay = float(os.getenv("PAYAUDIT_FAULT_DELAY_SECONDS", "0") or 0)
    if delay > 0:
        log.warning("fault injection: upstream extract delayed by %.0fs (PAYAUDIT_FAULT_DELAY_SECONDS)", delay)
        time.sleep(delay)


def run_audit(as_of: str | None = None, cfg: dict | None = None, acfg: dict | None = None,
              paths: AuditPaths | None = None, now: datetime | None = None) -> dict:
    cfg = cfg or load_config()
    acfg = acfg or load_audit_config()
    paths = paths or audit_paths(acfg)
    paths.output_dir.mkdir(parents=True, exist_ok=True)
    now = now or utcnow()
    as_of_ts = pd.Timestamp(as_of or cfg["default_as_of"])
    run_id = "audit_" + now.strftime("%Y%m%dT%H%M%SZ")
    t0 = time.perf_counter()
    meta = {"run_id": run_id, "started_at": iso(now), "as_of": f"{as_of_ts:%Y-%m-%d}", "status": "RUNNING",
            "git_commit": os.getenv("GIT_COMMIT") or git_commit_hash(), "log_file": os.getenv("PAYAUDIT_LOG_FILE", ""),
            "invoice_source": str(paths.invoice_csv), "alert_threshold": acfg["alerts"]["critical_disputes_threshold"]}
    stages = _Stages()
    log.info("AUDIT RUN %s | as-of %s | code %s", run_id, meta["as_of"], meta["git_commit"])
    try:
        def extract():
            _fault_delay()
            return extract_raw(cfg, get_engine(cfg))
        raw = stages.run("extract", extract)
        lines = stages.run("load", lambda: load_invoice_lines(paths.invoice_csv))
        result, v, latest = stages.run("rules", lambda: audit_frames(raw, lines, cfg, acfg, as_of_ts))
        with DisputeStore(paths.db) as store:
            counts = stages.run("disputes", lambda: store.raise_disputes(result.findings, acfg, run_id, now))
            db = store.frame()
            sla = sla_report(db, now)
        stages.run("publish", lambda: _publish(paths, run_id, result, db))

        in_run = db[db["dispute_key"].isin(result.findings["dispute_key"])]
        new = db[db["first_run_id"] == run_id]
        meta.update({
            "status": "SUCCESS",
            "lines_audited": result.lines_audited,
            "rules": len(acfg["rules"]),
            "checks": v.counts(),
            "data_latest_date": f"{latest:%Y-%m-%d}" if latest is not None else None,
            "data_lag_days": int((as_of_ts - latest).days) if latest is not None else None,
            "disputes_in_run": len(in_run), "disputes_new": counts["new"], "disputes_existing": counts["existing"],
            "critical_new": int((new["severity"] == "CRITICAL").sum()),
            "critical_in_run": int((in_run["severity"] == "CRITICAL").sum()),
            "value_at_risk": round(float(in_run["value_at_risk"].sum()), 2),
            "by_rule": result.rule_stats.to_dict("records"),
            "by_owner": _counts(in_run, "owner"), "by_severity": _counts(in_run, "severity"),
            "by_state": _counts(db, "state"),
            "open_disputes": int((~db["state"].isin(CLOSED)).sum()),
            "sla": {k: sla[k] for k in ["open", "breached", "due_24h", "closed", "closed_late", "breached_value"]},
        })
        log.info("Audited %d lines: %d disputes in run (%d new, %d critical new), value at risk $%s, "
                 "SLA breaches %d", meta["lines_audited"], meta["disputes_in_run"], meta["disputes_new"],
                 meta["critical_new"], f"{meta['value_at_risk']:,.2f}", sla["breached"])
    except Exception as exc:  # noqa: BLE001 — any failure must be recorded for ops, then re-raised as exit code
        meta.update(status="FAILED", failed_stage=stages.current, error_type=type(exc).__name__,
                    error_message=str(exc)[:500])
        log.error("AUDIT RUN FAILED in stage %s: %s: %s", stages.current, type(exc).__name__, exc)
    meta["stage_timings"] = stages.timings
    meta["duration_seconds"] = round(time.perf_counter() - t0, 2)
    meta["finished_at"] = iso(utcnow())
    write_meta(paths, meta)
    log.info("AUDIT RUN %s %s in %.2fs", run_id, meta["status"], meta["duration_seconds"])
    return meta


def _counts(df: pd.DataFrame, col: str) -> dict:
    return {str(k): int(v) for k, v in df[col].value_counts().sort_index().items()} if not df.empty else {}


def _publish(paths: AuditPaths, run_id: str, result: AuditResult, db: pd.DataFrame) -> None:
    out = paths.runs_dir / run_id
    out.mkdir(parents=True, exist_ok=True)
    result.rule_stats.to_csv(out / "rule_summary.csv", index=False)
    db[db["dispute_key"].isin(result.findings["dispute_key"])].to_csv(out / "disputes.csv", index=False)


def write_meta(paths: AuditPaths, meta: dict) -> None:
    paths.output_dir.mkdir(parents=True, exist_ok=True)
    paths.latest_run.write_text(json.dumps(meta, indent=2, default=str), encoding="utf-8")
    run_dir = paths.runs_dir / meta["run_id"]
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "run_meta.json").write_text(json.dumps(meta, indent=2, default=str), encoding="utf-8")
    new = not paths.history.exists()
    with open(paths.history, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=HISTORY_FIELDS, extrasaction="ignore")
        if new:
            w.writeheader()
        w.writerow({**meta, "sla_breached": meta.get("sla", {}).get("breached", "")})


def read_meta(paths: AuditPaths) -> dict | None:
    try:
        return json.loads(Path(paths.latest_run).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def read_history(paths: AuditPaths) -> pd.DataFrame:
    if not paths.history.exists():
        return pd.DataFrame(columns=HISTORY_FIELDS)
    return pd.read_csv(paths.history)
