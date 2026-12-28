"""Operations tooling: healthcheck/cleanup scripts (real bash via subprocess), diagnose,
the optional LLM guardrail, the dashboard generator and the alert decision."""
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest

from payaudit import llm
from payaudit.alerts import alert_decision
from payaudit.dashboard import bar_chart, build_html, write_dashboard
from payaudit.diagnose import RUNBOOKS, diagnose
from payaudit.runner import write_meta
from src.config import PROJECT_ROOT

SCRIPTS = PROJECT_ROOT / "scripts"


def find_bash():
    """Git Bash on Windows (not the WSL launcher), system bash elsewhere."""
    if os.name == "nt":
        for c in [r"C:\Program Files\Git\bin\bash.exe", r"C:\Program Files (x86)\Git\bin\bash.exe"]:
            if Path(c).exists():
                return c
        return None
    return shutil.which("bash")


BASH = find_bash()
needs_bash = pytest.mark.skipif(BASH is None, reason="bash not available")


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def meta(**kw):
    now = datetime.now(UTC)
    m = {"run_id": "audit_test", "status": "SUCCESS", "started_at": iso(now - timedelta(seconds=5)),
         "finished_at": iso(now), "duration_seconds": 4.2, "data_lag_days": 0, "data_latest_date": "2026-11-30",
         "as_of": "2026-11-30", "lines_audited": 100, "disputes_in_run": 3, "disputes_new": 3, "critical_new": 1,
         "critical_in_run": 1, "value_at_risk": 123.45, "rules": 12, "open_disputes": 3,
         "stage_timings": {"extract": 1.0, "load": 0.2, "rules": 2.5, "disputes": 0.3, "publish": 0.2},
         "sla": {"open": 3, "breached": 0, "due_24h": 1, "closed": 0, "closed_late": 0, "breached_value": 0.0},
         "by_rule": [{"rule_id": "AUD-04", "name": "Overbilling", "severity": "HIGH", "owner": "CARRIER/VENDOR",
                      "reuses": "", "hits": 2, "disputes": 2, "value_at_risk": 100.0}],
         "by_owner": {"CARRIER/VENDOR": 2, "AUDITOR": 1}, "by_severity": {"HIGH": 2, "CRITICAL": 1},
         "by_state": {"ROUTED": 3}, "git_commit": "abc1234", "log_file": ""}
    m.update(kw)
    return m


def health(paths, env_extra=None):
    env = {**os.environ, "PAYAUDIT_OUTPUT_DIR": paths.output_dir.as_posix(),
           "PAYAUDIT_LOG_DIR": paths.log_dir.as_posix(), "PYTHON": Path(sys.executable).as_posix(),
           **(env_extra or {})}
    p = subprocess.run([BASH, (SCRIPTS / "healthcheck.sh").as_posix()], env=env, capture_output=True, text=True,
                       timeout=60)
    return p.returncode, p.stdout + p.stderr


# ---------------------------------------------------------------- healthcheck.sh exit codes
@needs_bash
def test_healthcheck_exit_2_without_run_metadata(audit_paths_tmp):
    rc, out = health(audit_paths_tmp)
    assert rc == 2, out
    assert "no run metadata" in out


@needs_bash
def test_healthcheck_exit_0_when_healthy(audit_paths_tmp):
    write_meta(audit_paths_tmp, meta())
    rc, out = health(audit_paths_tmp)
    assert rc == 0, out
    assert "HEALTHY" in out and out.count("OK -") == 4


@needs_bash
@pytest.mark.parametrize("kw, env, failed_check", [
    ({"status": "FAILED", "error_type": "SourceSchemaError", "data_lag_days": None}, {}, "last_run_status"),
    ({"finished_at": iso(datetime.now(UTC) - timedelta(hours=30))}, {}, "run_age"),
    ({"data_lag_days": 9}, {}, "data_freshness"),
    ({"duration_seconds": 45.0}, {"HEALTH_MAX_DURATION_SECONDS": "30"}, "run_duration"),
])
def test_healthcheck_exit_1_on_each_failed_check(audit_paths_tmp, kw, env, failed_check):
    write_meta(audit_paths_tmp, meta(**kw))
    rc, out = health(audit_paths_tmp, env)
    assert rc == 1, out
    assert f"CHECK {failed_check} FAIL" in out and "UNHEALTHY" in out


@needs_bash
def test_healthcheck_counts_error_lines_in_the_run_log(audit_paths_tmp):
    log = audit_paths_tmp.log_dir / "audit_20261201T000000Z.log"
    log.parent.mkdir(parents=True)
    log.write_text("2026-12-01 00:00:00 | INFO    | payaudit           | ok\n"
                   "2026-12-01 00:00:01 | ERROR   | payaudit           | boom\n", encoding="utf-8")
    write_meta(audit_paths_tmp, meta(log_file=log.as_posix()))
    rc, out = health(audit_paths_tmp)
    assert rc == 1 and "CHECK log_errors FAIL - 1 ERROR line" in out, out


# ---------------------------------------------------------------- cleanup.sh retention
@needs_bash
def test_cleanup_respects_retention_and_dry_run(audit_paths_tmp):
    logs, runs = audit_paths_tmp.log_dir, audit_paths_tmp.runs_dir
    logs.mkdir(parents=True)
    old_time = time.time() - 40 * 86400
    for name in ["audit_20261001T000000Z.log", "audit_20261228T000000Z.log"]:
        (logs / name).write_text("x")
    os.utime(logs / "audit_20261001T000000Z.log", (old_time, old_time))
    for i in range(7):                                     # 7 old run folders, newest 5 protected
        d = runs / f"audit_2026100{i}T000000Z"
        d.mkdir(parents=True)
        os.utime(d, (old_time, old_time))
    env = {**os.environ, "PAYAUDIT_OUTPUT_DIR": audit_paths_tmp.output_dir.as_posix(),
           "PAYAUDIT_LOG_DIR": logs.as_posix()}
    script = (SCRIPTS / "cleanup.sh").as_posix()
    dry = subprocess.run([BASH, script, "--dry-run"], env=env, capture_output=True, text=True, timeout=60)
    assert dry.returncode == 0 and "would delete 1 log(s)" in dry.stdout and "2 run folder(s)" in dry.stdout
    assert len(list(runs.iterdir())) == 7
    real = subprocess.run([BASH, script], env=env, capture_output=True, text=True, timeout=60)
    assert real.returncode == 0, real.stdout + real.stderr
    assert [p.name for p in logs.iterdir()] == ["audit_20261228T000000Z.log"]
    assert sorted(p.name for p in runs.iterdir())[0] == "audit_20261002T000000Z"
    assert len(list(runs.iterdir())) == 5


# ---------------------------------------------------------------- diagnose
def test_diagnose_healthy_run(audit_paths_tmp):
    write_meta(audit_paths_tmp, meta())
    rep = diagnose(audit_paths_tmp, use_llm=False)
    assert rep["status"] == "OK" and rep["findings"] == []


def test_diagnose_without_metadata(audit_paths_tmp):
    rep = diagnose(audit_paths_tmp, use_llm=False)
    assert rep["primary"]["code"] == "NO_RUN_METADATA"


@pytest.mark.parametrize("error_type, code, runbook", [
    ("SourceSchemaError", "DATA_SOURCE_CORRUPT", "data"),
    ("FileNotFoundError", "DATA_SOURCE_MISSING", "data"),
    ("OperationalError", "DATABASE_UNAVAILABLE", "data"),
    ("ZeroDivisionError", "AUDIT_RUN_FAILED", "failed"),
])
def test_diagnose_maps_failures_to_root_cause_and_runbook(audit_paths_tmp, error_type, code, runbook):
    write_meta(audit_paths_tmp, meta(status="FAILED", failed_stage="load", error_type=error_type,
                                     error_message="boom", data_lag_days=None))
    rep = diagnose(audit_paths_tmp, use_llm=False)
    assert rep["status"] == "INCIDENT"
    assert rep["primary"]["code"] == code and rep["primary"]["runbook"] == RUNBOOKS[runbook]
    assert rep["primary"]["severity"] == "P1" and rep["primary"]["next_steps"]


def test_diagnose_slow_run_names_the_slowest_stage(audit_paths_tmp, monkeypatch):
    monkeypatch.setenv("HEALTH_MAX_DURATION_SECONDS", "20")
    log = audit_paths_tmp.log_dir / "audit_20261201T000000Z.log"
    log.parent.mkdir(parents=True)
    log.write_text("2026-12-01 00:00:00 | WARNING | payaudit           | fault injection: upstream extract "
                   "delayed by 25s (PAYAUDIT_FAULT_DELAY_SECONDS)\n", encoding="utf-8")
    write_meta(audit_paths_tmp, meta(duration_seconds=27.5, log_file=str(log),
                                     stage_timings={"extract": 26.0, "load": 0.5, "rules": 1.0}))
    rep = diagnose(audit_paths_tmp, use_llm=False)
    f = rep["primary"]
    assert f["code"] == "RUN_TOO_SLOW" and f["evidence"]["slowest_stage"] == "extract"
    assert "fault-injection" in f["likely_root_cause"] and f["runbook"] == RUNBOOKS["health"]
    assert any("fault injection" in ln for ln in rep["log_excerpt"])


def test_diagnose_flags_sla_breach_and_stale_data(audit_paths_tmp):
    write_meta(audit_paths_tmp, meta(data_lag_days=10, sla={"open": 5, "breached": 2, "due_24h": 0, "closed": 0,
                                                            "closed_late": 0, "breached_value": 99.0}))
    codes = [f["code"] for f in diagnose(audit_paths_tmp, use_llm=False)["findings"]]
    assert "DATA_STALE" in codes and "SLA_BREACH" in codes


def test_runbooks_referenced_by_diagnose_exist():
    for path in RUNBOOKS.values():
        text = (PROJECT_ROOT / path).read_text(encoding="utf-8")
        for section in ["Symptoms", "Diagnosis", "Resolution", "Escalation"]:
            assert section in text, f"{path} lacks {section}"


# ---------------------------------------------------------------- optional LLM layer
def test_llm_skipped_cleanly_without_key(monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    out = llm.explain({"x": 1})
    assert out["executed"] is False and "not set" in out["reason"]


def test_llm_reply_accepted_only_when_grounded_in_facts():
    facts = {"findings": [{"code": "DATA_SOURCE_CORRUPT", "error_type": "SourceSchemaError",
                           "file": "invoice_lines.csv", "duration": 4.2, "lines": 50097}]}
    good = llm.explain(facts, call=lambda f: "The run failed with SourceSchemaError while reading "
                                             "invoice_lines.csv after 4.2 seconds; 50,097 lines were expected.")
    assert good["executed"] and good["validated"]
    invented = llm.explain(facts, call=lambda f: "About 12 lines in payments.csv failed rule AUD-07.")
    assert invented["executed"] and not invented["validated"]
    assert {"12", "payments.csv", "AUD-07"} <= set(invented["unsupported"])


def test_llm_call_failure_is_contained():
    def boom(_):
        raise TimeoutError("slow")
    out = llm.explain({"a": 1}, call=boom)
    assert out["executed"] and not out["validated"] and "TimeoutError" in out["reason"]


# ---------------------------------------------------------------- dashboard
def test_dashboard_contains_kpis_charts_and_no_external_scripts(audit_paths_tmp):
    write_meta(audit_paths_tmp, meta())
    page = write_dashboard(audit_paths_tmp)
    html = page.read_text(encoding="utf-8")
    assert "<title>Invoice Audit Ops Dashboard</title>" in html
    for text in ["Lines audited", "Value at risk", "SLA breaches", "Run history", "AUD-04", "$123.45"]:
        assert text in html
    assert "<script src" not in html and "http://" not in html
    assert html.count('class="tile') >= 8
    data = json.loads((page.parent / "latest_run.json").read_text(encoding="utf-8"))
    assert data["run_id"] == "audit_test"
    assert (page.parent / "run_history.json").exists()


def test_dashboard_without_runs_and_with_failed_run():
    assert "No audit run has completed yet" in build_html(None, pd.DataFrame(), None, {})
    html = build_html(meta(status="FAILED", error_type="SourceSchemaError", failed_stage="load"),
                      pd.DataFrame(), pd.DataFrame(), {})
    assert "SourceSchemaError" in html and "FAILED" in html


def test_bar_chart_escapes_labels():
    svg = bar_chart({"<b>x</b>": 3}, "t")
    assert "<b>" not in svg and "&lt;b&gt;" in svg


# ---------------------------------------------------------------- alerts
def test_alert_decision(audit_paths_tmp):
    write_meta(audit_paths_tmp, meta(critical_new=5))
    assert alert_decision(audit_paths_tmp, threshold=25)["alert"] is False
    forced = alert_decision(audit_paths_tmp, threshold=0, mode="forced-alert")
    assert forced["alert"] and "5 new CRITICAL disputes > threshold 0" in forced["reasons"][0]
    assert forced["title"].startswith("Audit alert ") and "| New CRITICAL disputes | 5 |" in forced["markdown"]
    known_only = meta(critical_new=0, critical_in_run=20)          # re-run: backlog only, no new CRITICAL
    write_meta(audit_paths_tmp, known_only)
    assert alert_decision(audit_paths_tmp, threshold=0)["alert"] is False
    drill = alert_decision(audit_paths_tmp, threshold=0, mode="forced-alert")
    assert drill["alert"] and "forced-alert drill (20 CRITICAL" in drill["reasons"][-1]
    unhealthy = alert_decision(audit_paths_tmp, threshold=25, health_exit_code=1)
    assert unhealthy["alert"] and "healthcheck failed" in unhealthy["reasons"][0]
