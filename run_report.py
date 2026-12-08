"""
run_report.py — ONE command produces the whole reporting pack.

    python run_report.py --period weekly    --as-of 2026-11-30
    python run_report.py --period monthly   --as-of 2026-11-30
    python run_report.py --period quarterly --as-of 2026-11-30
    python run_report.py --period monthly   --as-of 2026-11-30 --force   # continue past a FAIL

Pipeline (each step is a module in src/):
    extract -> validate -> transform -> reconcile -> publish curated layer -> SQL tie-out
    -> GATE (stop on FAIL) -> metrics -> AI commentary -> tracker -> charts
    -> Excel report + HTML dashboard + PowerPoint deck -> run history

Outputs: output/<period>_<as-of>/   (+ output/run.log, output/run_history.csv)
Exit codes: 0 = success, 2 = stopped by validation gate, 1 = unexpected error.
"""
from __future__ import annotations

import argparse
import logging
import sys
import time
from datetime import datetime
from pathlib import Path

import pandas as pd

from src import charts
from src.commentary import generate_commentary
from src.config import PROJECT_ROOT, load_config, path_from_config
from src.db import describe_engine, get_engine
from src.extract import extract_raw, run_sql
from src.insights import build_headlines, build_risks
from src.metrics import compute_metrics
from src.periods import build_period
from src.report_dashboard import write_dashboard
from src.report_deck import build_deck
from src.report_excel import write_management_report
from src.run_logger import append_run_history, git_commit_hash, setup_logging
from src.tracker import run_tracker
from src.transform import build_reporting_model, publish_curated
from src.validation import (ValidationFailed, enforce_gate, freshness_check, reconcile,
                            run_quality_checks, sql_tie_out, write_validation_report)

log = logging.getLogger("run_report")


def filter_segment(model: dict, segment: str) -> dict:
    """The reporting model restricted to one segment (for the dashboard filter)."""
    return {"txn": model["txn"][model["txn"]["segment"] == segment],
            "clients": model["clients"][model["clients"]["segment"] == segment],
            "pipeline": model["pipeline"][model["pipeline"]["segment"] == segment],
            "cube": model["cube"][model["cube"]["segment"] == segment],
            "finance": model["finance"][model["finance"]["segment"] == segment]}


def run(period: str, as_of: str, force: bool = False, cfg: dict | None = None,
        output_root: Path | None = None) -> dict:
    """Run the full pipeline. Returns a summary dict (also used by tests)."""
    t0 = time.perf_counter()
    started = datetime.now()
    cfg = cfg or load_config()
    output_root = output_root or path_from_config(cfg, "output_dir")
    p = build_period(period, as_of)
    out = output_root / p.run_id
    out.mkdir(parents=True, exist_ok=True)
    commit = git_commit_hash()
    run_info = {"run_id": p.run_id, "generated": started.strftime("%Y-%m-%d %H:%M"), "git_commit": commit,
                "thresholds": f"WARN > {cfg['validation']['reconciliation_warn_pct']}%, "
                              f"FAIL > {cfg['validation']['reconciliation_fail_pct']}%"}
    log.info("=" * 70)
    log.info("RUN %s | %s | window %s | code %s", p.run_id, p.name, p.current.label(), commit)

    # ---- 1. extract
    engine = get_engine(cfg)
    log.info("Database: %s", describe_engine(engine))
    raw = extract_raw(cfg, engine)

    # ---- 2. validate + transform + reconcile
    v = run_quality_checks(raw, cfg)
    model = build_reporting_model(v.clean)
    vc = cfg["validation"]
    v.reconciliation, rec_results = reconcile(model["cube"], p.as_of, vc["reconciliation_warn_pct"],
                                              vc["reconciliation_fail_pct"])
    v.results += rec_results
    publish_curated(engine, model)
    _, end = p.current.s()
    sql_total = run_sql(engine, "monthly_revenue_by_segment_product", end=end)["fee_revenue"].sum()
    pandas_total = model["txn"].loc[model["txn"]["txn_date"] <= p.as_of, "fee_revenue"].sum()
    v.results.append(sql_tie_out(float(sql_total), float(pandas_total)))
    v.results.append(freshness_check(model["txn"]["txn_date"].max(), p.current.start, p.current.end))
    write_validation_report(v, out / "validation_report.xlsx", run_info)

    record = {"run_id": p.run_id, "run_started": started.isoformat(timespec="seconds"), "period": period,
              "as_of": p.as_of.strftime("%Y-%m-%d"), "validation_status": v.overall_status,
              "checks_pass": v.counts()["PASS"], "checks_warn": v.counts()["WARN"],
              "checks_fail": v.counts()["FAIL"], "raw_transactions": len(raw["transactions"]),
              "clean_transactions": len(v.clean["transactions"]), "rows_quarantined": len(v.quarantine),
              "reconciliation_breaks": int((v.reconciliation["status"] != "PASS").sum()),
              "git_commit": commit, "output_dir": str(out)}

    # ---- 3. GATE: stop before any leadership output if a check FAILED
    try:
        enforce_gate(v, force)
    except ValidationFailed as exc:
        log.error("RUN STOPPED — %s", exc)
        log.error("See %s. Fix the data, or re-run with --force to override.", out / "validation_report.xlsx")
        record.update(status="STOPPED", runtime_seconds=round(time.perf_counter() - t0, 2))
        append_run_history(output_root, record)
        return {"status": "STOPPED", "exit_code": 2, "output_dir": out, "validation": v,
                "runtime_seconds": record["runtime_seconds"]}

    # ---- 4. metrics (all segments + one view per segment for the dashboard filter)
    m = compute_metrics(model, p, cfg, engine)
    views = {"all": m}
    for seg in sorted(model["clients"]["segment"].unique()):
        views[seg] = compute_metrics(filter_segment(model, seg), p, cfg)

    # ---- 5. commentary, tracker, insights
    c = generate_commentary(m, v, cfg, model, out)
    tracker = run_tracker(path_from_config(cfg, "tracker_xlsx"), p.as_of, cfg["tracker"]["due_soon_days"], out)
    risks = build_risks(m, v)
    headlines = build_headlines(m, v, tracker, risks)

    # ---- 6. charts (PNG for the deck)
    prod = m.tables["by_product"]
    figs = {
        "trend": charts.revenue_trend_vs_budget(m.tables["trend"], "Monthly fee revenue vs budget ($M)"),
        "contribution": charts.diverging_bars(prod, "product", "growth_contribution_pct",
                                              "Share of YoY revenue growth by product (%)", height=420),
        "product_vs_budget": charts.diverging_bars(prod, "product", "vs_budget_pct",
                                                   "Product revenue vs budget (%)", height=420),
        "funnel": charts.pipeline_funnel(m.tables["pipeline_stage"], "Pipeline funnel (open + won in period)",
                                         height=460),
        "pipeline_product": charts.ranked_bars(m.tables["pipeline_by_product"], "product", "weighted_value",
                                               "Weighted open pipeline by product", height=460),
    }
    # pixel sizes match each chart's slot on the slide (aspect ratio) -> readable text
    sizes = {"trend": (950, 420), "contribution": (660, 380), "product_vs_budget": (660, 380),
             "funnel": (660, 350), "pipeline_product": (660, 350)}
    pngs = charts.export_pngs(figs, out / "charts", sizes)

    # ---- 7. the three leadership outputs
    write_management_report(out / "management_report.xlsx", m, v, c, tracker, model, cfg, run_info)
    write_dashboard(out / "dashboard.html", views, v, c, cfg, headlines["title"])
    build_deck(out / "qbr_deck.pptx", m, c, headlines, risks, tracker, pngs, cfg, run_info)

    runtime = round(time.perf_counter() - t0, 2)
    status = "FORCED" if v.overall_status == "FAIL" else "SUCCESS"
    record.update(status=status, kpis=len(m.kpis), commentary_source=c.source, runtime_seconds=runtime)
    append_run_history(output_root, record)
    log.info("RUN %s %s in %.2fs -> %s", p.run_id, status, runtime, out)
    return {"status": status, "exit_code": 0, "output_dir": out, "runtime_seconds": runtime,
            "metrics": m, "validation": v, "commentary": c, "headlines": headlines,
            "outputs": sorted(str(f.relative_to(out)) for f in out.rglob("*") if f.is_file())}


def main(argv: list[str] | None = None) -> int:
    cfg = load_config()
    parser = argparse.ArgumentParser(description="Payments business management reporting pack.")
    parser.add_argument("--period", required=True, choices=["weekly", "monthly", "quarterly"])
    parser.add_argument("--as-of", default=cfg["default_as_of"], help="YYYY-MM-DD (default from config.yaml)")
    parser.add_argument("--force", action="store_true", help="continue even if a validation check FAILs")
    args = parser.parse_args(argv)
    try:
        pd.Timestamp(args.as_of)
    except ValueError:
        parser.error(f"--as-of must be a date like 2026-11-30, got {args.as_of!r}")

    setup_logging(path_from_config(cfg, "output_dir"))
    try:
        result = run(args.period, args.as_of, args.force, cfg)
    except Exception:
        log.exception("Run failed with an unexpected error")
        return 1
    if result["status"] != "STOPPED":
        print(f"\nDone in {result['runtime_seconds']}s. Outputs in {result['output_dir']}:")
        for f in result["outputs"]:
            print(f"  {f}")
    return result["exit_code"]


if __name__ == "__main__":
    sys.exit(main())
