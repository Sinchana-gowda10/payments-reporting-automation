"""End-to-end tests of run_report.run() on a COPY of the generated data.

They prove the validation gate really protects leadership outputs:
  - a reconciliation break above 5% FAILs and the run STOPS before any deck is built
  - --force lets the analyst override, and the run is recorded as FORCED
  - the default data (one ~3% break) completes with a WARN and every output is produced
Skipped automatically if the synthetic data has not been generated yet.
"""
import copy
import shutil

import pandas as pd
import pytest

import run_report
from src.config import PROJECT_ROOT, load_config

DATA = PROJECT_ROOT / "data"
needs_data = pytest.mark.skipif(not (DATA / "payments.db").exists(),
                                reason="run `python generate_data.py` first")


def _cfg_for(tmp_path):
    """A private copy of the config whose data/output paths point into tmp_path."""
    cfg = copy.deepcopy(load_config())          # deepcopy: never mutate the cached config
    data = tmp_path / "data"
    shutil.copytree(DATA, data)
    for key, name in [("data_dir", ""), ("sqlite_db", "payments.db"),
                      ("pipeline_csv", "sales_pipeline.csv"), ("finance_xlsx", "finance_budget.xlsx"),
                      ("tracker_xlsx", "action_tracker.xlsx")]:
        cfg["paths"][key] = str(data / name) if name else str(data)
    cfg["paths"]["output_dir"] = str(tmp_path / "output")
    cfg["env"] = {"anthropic_api_key": "", "disable_llm": True, "db_url": ""}  # offline + SQLite
    return cfg, data


def _inflate_ledger(finance_path, month="2026-10-01", segment="Corporate", factor=1.08):
    """Simulate a finance ledger that disagrees with transactions by ~8% for one segment-month."""
    fin = pd.read_excel(finance_path, sheet_name="budget_vs_actual")
    mask = (pd.to_datetime(fin["month"]) == pd.Timestamp(month)) & (fin["segment"] == segment)
    assert mask.any()
    fin["actual_revenue"] = fin["actual_revenue"].astype(float)
    fin.loc[mask, "actual_revenue"] *= factor
    with pd.ExcelWriter(finance_path) as xw:
        fin.to_excel(xw, sheet_name="budget_vs_actual", index=False)


@needs_data
def test_large_reconciliation_break_stops_run_before_leadership_outputs(tmp_path):
    cfg, data = _cfg_for(tmp_path)
    _inflate_ledger(data / "finance_budget.xlsx")
    out_root = tmp_path / "output"

    result = run_report.run("monthly", "2026-11-30", cfg=cfg, output_root=out_root)

    assert result["status"] == "STOPPED" and result["exit_code"] == 2
    assert result["validation"].overall_status == "FAIL"
    out = result["output_dir"]
    assert (out / "validation_report.xlsx").exists()        # analyst can see WHY
    for leadership_file in ["qbr_deck.pptx", "management_report.xlsx", "dashboard.html"]:
        assert not (out / leadership_file).exists()
    history = pd.read_csv(out_root / "run_history.csv")
    assert history.iloc[-1]["status"] == "STOPPED"


@needs_data
def test_force_overrides_the_gate_and_is_recorded(tmp_path):
    cfg, data = _cfg_for(tmp_path)
    _inflate_ledger(data / "finance_budget.xlsx")

    result = run_report.run("monthly", "2026-11-30", force=True, cfg=cfg, output_root=tmp_path / "output")

    assert result["status"] == "FORCED" and result["exit_code"] == 0
    assert (result["output_dir"] / "qbr_deck.pptx").exists()


@needs_data
def test_default_data_completes_with_warn_and_all_outputs(tmp_path):
    cfg, _ = _cfg_for(tmp_path)
    result = run_report.run("monthly", "2026-11-30", cfg=cfg, output_root=tmp_path / "output")

    assert result["status"] == "SUCCESS"
    assert result["validation"].overall_status == "WARN"    # the ~3% break is flagged, not hidden
    for f in ["validation_report.xlsx", "management_report.xlsx", "dashboard.html", "qbr_deck.pptx",
              "commentary.md", "followups.md", "ai_payload_sent.json"]:
        assert f in result["outputs"], f
    assert result["commentary"].source == "rule-based"     # offline fallback used
    assert len(result["metrics"].kpis) >= 10
    # headlines are insights (carry a number), not topic labels like "Revenue"
    for key in ["exec", "revenue", "segment_product", "pipeline"]:
        assert any(ch.isdigit() for ch in result["headlines"][key]), result["headlines"][key]
