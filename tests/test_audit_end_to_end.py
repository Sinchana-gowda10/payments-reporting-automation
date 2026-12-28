"""End-to-end audit on the generated synthetic data (skipped until `python generate_data.py` ran).

Proves the measured headline numbers: every injected defect is found, nothing else is,
re-runs are idempotent, and a broken source produces a FAILED run record (not a crash)."""
import json

import pytest

from payaudit.__main__ import main as cli
from payaudit.config import AuditPaths, load_audit_config
from payaudit.invoices import write_invoice_lines
from payaudit.runner import read_history, run_audit
from src.config import PROJECT_ROOT, load_config
from src.db import get_engine
from src.extract import run_sql

needs_data = pytest.mark.skipif(not (PROJECT_ROOT / "data" / "payments.db").exists(),
                                reason="run `python generate_data.py` first")


@pytest.fixture(scope="module")
def generated(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("e2e")
    acfg = load_audit_config()
    paths = AuditPaths(invoice_csv=tmp / "invoice_lines.csv", output_dir=tmp / "audit", log_dir=tmp / "logs")
    engine = get_engine(load_config())
    clients = set(run_sql(engine, "raw_clients")["client_id"].dropna().astype(str))
    write_invoice_lines(run_sql(engine, "raw_transactions"), acfg, paths.invoice_csv, clients)
    return acfg, paths


@needs_data
def test_full_audit_finds_every_injected_defect(generated):
    acfg, paths = generated
    m = run_audit(acfg=acfg, paths=paths)
    assert m["status"] == "SUCCESS", m.get("error_message")
    assert m["lines_audited"] == 50_097
    rules = {r["rule_id"]: r for r in m["by_rule"]}
    gen = acfg["invoice_generation"]
    assert rules["AUD-11"]["hits"] == gen["missing_reference"]
    assert rules["AUD-06"]["hits"] == gen["currency_mismatch"]
    assert rules["AUD-03"]["hits"] == gen["rate_outside_contract"]
    assert rules["AUD-02"]["hits"] == 25 + gen["duplicate_invoices"]     # v1 exact duplicates + injected
    assert rules["AUD-01"]["hits"] == 12 + 8                             # negative fee + zero value (v1)
    assert rules["AUD-12"]["disputes"] == 1                              # the Nov-2026 Middle Market break
    assert m["disputes_in_run"] == m["disputes_new"] == sum(r["disputes"] for r in m["by_rule"])
    assert set(m["by_owner"]) <= {"CARRIER/VENDOR", "BUSINESS_TEAM", "AUDITOR"}
    assert m["sla"]["breached"] == 0 and m["data_lag_days"] == 0


@needs_data
def test_rerun_is_idempotent_and_cli_lists_and_resolves(generated, monkeypatch, capsys):
    acfg, paths = generated
    m = run_audit(acfg=acfg, paths=paths)
    assert m["disputes_new"] == 0 and m["disputes_existing"] == m["disputes_in_run"]
    monkeypatch.setenv("PAYAUDIT_OUTPUT_DIR", str(paths.output_dir))
    assert cli(["disputes", "list", "--severity", "CRITICAL", "--limit", "5"]) == 0
    assert "CRITICAL" in capsys.readouterr().out
    assert cli(["disputes", "resolve", "1", "--note", "credit note CN-1"]) == 0
    assert cli(["disputes", "resolve", "1"]) == 3                          # already closed
    assert cli(["disputes", "sla-report", "--json"]) == 0
    out = capsys.readouterr().out
    rep = json.loads(out[out.index("{"):])
    assert rep["closed"] == 1 and rep["open"] == m["disputes_in_run"] - 1 and rep["breached"] == 0
    assert cli(["disputes", "sla-report", "--now", "2030-01-01T00:00:00Z", "--fail-on-breach"]) == 1


@needs_data
def test_corrupt_source_records_a_failed_run(generated, tmp_path):
    acfg, paths = generated
    bad = tmp_path / "invoice_lines.csv"
    bad.write_text(paths.invoice_csv.read_text(encoding="utf-8")[:3000].replace("billed_amount", "amount_billed"),
                   encoding="utf-8")
    broken = AuditPaths(invoice_csv=bad, output_dir=paths.output_dir, log_dir=paths.log_dir)
    m = run_audit(acfg=acfg, paths=broken)
    assert m["status"] == "FAILED" and m["failed_stage"] == "load" and m["error_type"] == "SourceSchemaError"
    hist = read_history(paths)
    assert hist["status"].tolist()[-1] == "FAILED" and len(hist) == 3
