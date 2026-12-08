"""
insights.py — turns numbers into INSIGHT HEADLINES ("Real-Time Payments drove 58% of
YoY growth") instead of labels ("Product performance").

Headlines are generated from the same KPIs/facts as everything else, so they update
automatically every run and can never disagree with the charts beneath them.
"""
from __future__ import annotations

import pandas as pd

from src.commentary import fmt_money, fmt_pct
from src.metrics import Metrics
from src.validation import ValidationOutcome


def _vs(pct: float | None, tol: float = 2.0) -> str:
    if pct is None or pd.isna(pct):
        return "with no budget"
    if abs(pct) <= 0.05:
        return "on budget"
    return f"{abs(pct):.1f}% {'ahead of' if pct > 0 else 'below'} budget"


def build_headlines(m: Metrics, v: ValidationOutcome, tracker: dict, risks: list[dict]) -> dict[str, str]:
    f, rev = m.facts, m.kpi("REV")
    name = m.period.name
    yoy = rev["yoy_change"]
    growth = f"{fmt_pct(yoy)} YoY" if yoy is not None else ""

    h = {}
    driver = f.get("growth_driver_product")
    h["title"] = (f"{name}: fee revenue {fmt_money(rev['value'])}, {_vs(rev['vs_budget_pct'])}"
                  + (f" and {growth}" if growth else "")
                  + (f", led by {driver}" if driver else ""))
    shortfall = f.get("worst_product_vs_budget")
    if driver and shortfall and (f.get("worst_product_vs_budget_amt") or 0) < 0:
        h["exec"] = (f"{driver} growth is carrying the plan; {shortfall} "
                     f"({fmt_money(f['worst_product_vs_budget_amt'])} vs budget) is the gap to close")
    else:
        h["exec"] = f"Revenue {_vs(rev['vs_budget_pct'])} with {growth} growth"
    h["revenue"] = (f"Revenue of {fmt_money(rev['value'])} is {_vs(rev['vs_budget_pct'])} "
                    f"({fmt_money(rev['vs_budget'], signed=True)}) and {growth}")
    if driver:
        h["segment_product"] = (f"{driver} drove {f['growth_driver_contribution_pct']:.0f}% of YoY growth; "
                                f"{shortfall} is {abs(f['worst_product_vs_budget_pct']):.1f}% below budget")
    else:
        h["segment_product"] = f"{f.get('best_segment_vs_budget', 'n/a')} leads vs budget"
    wp, wr = m.kpi("PIPE_WEIGHTED"), m.kpi("WIN_RATE")
    wr_txt = (f"; win rate {wr['value']:.1f}% ({wr['pop_change']:+.1f}pp {m.period.pop_label})"
              if wr["value"] is not None and wr["pop_change"] is not None else "")
    h["pipeline"] = (f"{fmt_money(wp['value'])} weighted pipeline, "
                     f"led by {f.get('top_pipeline_product', 'n/a')}{wr_txt}")
    n_red = sum(r["rag"] == "red" for r in risks)
    n_amber = sum(r["rag"] == "amber" for r in risks)
    h["risks"] = (f"{len(risks)} items need leadership attention"
                  + (f" — {n_red} red, {n_amber} amber" if risks else "")
                  + (": " + risks[0]["headline"] if risks else ""))
    c = tracker["counts"]
    h["actions"] = (f"{c['overdue']} actions overdue and {c['due_this_week']} due this week "
                    f"— owners have follow-ups drafted")
    return h


def build_risks(m: Metrics, v: ValidationOutcome) -> list[dict]:
    """Variances and data issues leadership needs to see, worst first."""
    risks = []
    f = m.facts
    if (f.get("worst_product_vs_budget_amt") or 0) < 0:
        risks.append({"area": "Revenue", "headline": f"{f['worst_product_vs_budget']} below budget",
                      "detail": f"{fmt_money(f['worst_product_vs_budget_amt'])} "
                                f"({fmt_pct(f['worst_product_vs_budget_pct'])}) vs budget",
                      "rag": "red" if f["worst_product_vs_budget_pct"] < -5 else "amber",
                      "next_step": "Product deep-dive: volume vs pricing drivers"})
    if (f.get("worst_segment_vs_budget_amt") or 0) < 0:
        risks.append({"area": "Revenue", "headline": f"{f['worst_segment_vs_budget']} segment below budget",
                      "detail": f"{fmt_money(f['worst_segment_vs_budget_amt'])} "
                                f"({fmt_pct(f['worst_segment_vs_budget_pct'])}) vs budget",
                      "rag": "red" if f["worst_segment_vs_budget_pct"] < -5 else "amber",
                      "next_step": "Segment head to confirm recovery plan"})
    exp = m.kpi("EXPENSE")
    if exp["vs_budget_pct"] is not None and exp["vs_budget_pct"] > 0:
        risks.append({"area": "Cost", "headline": "Operating expense over budget",
                      "detail": f"{fmt_pct(exp['vs_budget_pct'])} vs budget "
                                f"({fmt_money(exp['vs_budget'], signed=True)}); margin "
                                f"{fmt_pct(m.kpi('MARGIN')['value'], signed=False)}",
                      "rag": "red" if exp["vs_budget_pct"] > 2 else "amber",
                      "next_step": "Review RTP technology & vendor costs"})
    rec = v.reconciliation
    if not rec.empty:
        for r in rec[rec["status"] != "PASS"].itertuples():
            risks.append({"area": "Data quality",
                          "headline": f"Ledger vs transactions variance — {r.month:%b %Y} {r.segment}",
                          "detail": f"{r.variance_pct:+.2f}% ({fmt_money(r.variance, signed=True)}) — {r.status}",
                          "rag": "red" if r.status == "FAIL" else "amber",
                          "next_step": "Finance to confirm before month-end close"})
    q = len(v.quarantine)
    if q:
        risks.append({"area": "Data quality", "headline": f"{q} source records quarantined",
                      "detail": "Duplicates, nulls, invalid dates, orphan IDs — excluded from KPIs",
                      "rag": "amber", "next_step": "Source-system owners to correct"})
    order = {"red": 0, "amber": 1, "green": 2}
    return sorted(risks, key=lambda r: order[r["rag"]])
