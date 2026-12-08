"""
metrics.py — every KPI in the reports is calculated HERE, once, and only here.

Why one module? If the Excel, the dashboard and the deck each calculated "revenue vs
budget" themselves they would eventually disagree. One definition -> one number.
Definitions are documented in data_dictionary.md (same IDs as below).

Inputs : the reporting model (transform.py) + a ReportingPeriod (periods.py)
Outputs: Metrics object with
    kpis    list of KPI dicts (value, prior, last-year, budget, changes, RAG status)
    tables  breakdowns (segment, product, region, trend, top clients, pipeline, ...)
    facts   headline facts used for insight titles and commentary (e.g. growth driver)
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field

import numpy as np
import pandas as pd
from sqlalchemy.engine import Engine

from src.extract import run_sql
from src.periods import ReportingPeriod, Window, prorate_monthly

log = logging.getLogger(__name__)

OPEN_STAGES = ["Prospect", "Proposal", "Negotiation"]
STAGE_ORDER = ["Prospect", "Proposal", "Negotiation", "Won", "Lost"]
# Probability of closing by stage — used for the weighted (risk-adjusted) pipeline
STAGE_PROBABILITY = {"Prospect": 0.10, "Proposal": 0.30, "Negotiation": 0.60}


@dataclass
class Metrics:
    period: ReportingPeriod
    kpis: list[dict] = field(default_factory=list)
    tables: dict[str, pd.DataFrame] = field(default_factory=dict)
    facts: dict = field(default_factory=dict)

    def kpi(self, kpi_id: str) -> dict:
        return next(k for k in self.kpis if k["id"] == kpi_id)

    def kpi_table(self) -> pd.DataFrame:
        return pd.DataFrame(self.kpis)


# ----------------------------------------------------------------------------------
# Small, testable building blocks
# ----------------------------------------------------------------------------------
def pct_change(current: float, base: float) -> float | None:
    """% change from base to current. None when there is no meaningful base."""
    if base is None or current is None or pd.isna(base) or base == 0:
        return None
    return (current - base) / abs(base) * 100.0


def safe_div(a: float, b: float) -> float | None:
    return None if b in (0, None) or pd.isna(b) else a / b


def rag_status(vs_budget_pct: float | None, change_pct: float | None,
               higher_is_better: bool, tolerance_pct: float) -> str:
    """Red / Amber / Green.
    With a budget: within ±tolerance = amber, otherwise green/red by direction.
    Without a budget: green if moving the right way vs prior period, red if not."""
    ref = vs_budget_pct if vs_budget_pct is not None else change_pct
    if ref is None:
        return "neutral"
    if vs_budget_pct is not None and abs(ref) <= tolerance_pct:
        return "amber"
    if vs_budget_pct is None and abs(ref) < 0.5:      # tiny move vs prior: not a signal
        return "neutral"
    good = ref > 0 if higher_is_better else ref < 0
    return "green" if good else "red"


def in_window(df: pd.DataFrame, w: Window, col: str = "txn_date") -> pd.DataFrame:
    return df[(df[col] >= w.start) & (df[col] <= w.end)]


def budget_in_window(cube: pd.DataFrame, w: Window, col: str, **filters) -> float:
    """Monthly budget/expense pro-rated by days to the window, optionally filtered."""
    df = cube
    for k, v in filters.items():
        df = df[df[k] == v]
    return float(prorate_monthly(df, w, [col])[col].sum())


def make_kpi(kpi_id: str, name: str, unit: str, value, prior=None, ly=None, budget=None,
             higher_is_better: bool = True, tolerance: float = 2.0) -> dict:
    """Assemble one KPI with all comparisons. unit: '$', '#', '%' (for % KPIs the
    changes are percentage POINTS, not % of %)."""
    is_pct = unit == "%"
    diff = (lambda a, b: None if a is None or b is None else a - b) if is_pct else pct_change
    pop, yoy = diff(value, prior), diff(value, ly)
    to_f = lambda x: None if x is None or pd.isna(x) else float(x)
    value, prior, ly, budget = to_f(value), to_f(prior), to_f(ly), to_f(budget)
    vs_b = None if budget is None or value is None else value - budget
    vs_b_pct = (vs_b if is_pct else pct_change(value, budget)) if budget is not None else None
    return {
        "id": kpi_id, "name": name, "unit": unit, "value": value,
        "prior": prior, "pop_change": pop, "last_year": ly, "yoy_change": yoy,
        "budget": budget, "vs_budget": vs_b, "vs_budget_pct": vs_b_pct,
        "change_type": "pp" if is_pct else "pct", "higher_is_better": higher_is_better,
        "status": rag_status(vs_b_pct, pop, higher_is_better, tolerance),
    }


# ----------------------------------------------------------------------------------
# Breakdowns
# ----------------------------------------------------------------------------------
def breakdown(model: dict, p: ReportingPeriod, by: str, with_budget: bool = True) -> pd.DataFrame:
    """Revenue by a dimension (segment / product / region) with PoP, YoY, vs budget, share."""
    txn = model["txn"]
    def rev(w):
        return in_window(txn, w).groupby(by)["fee_revenue"].sum()
    df = pd.DataFrame({"revenue": rev(p.current), "prior": rev(p.prior), "last_year": rev(p.last_year)})
    df = df.fillna(0.0)
    df["pop_pct"] = [pct_change(c, b) for c, b in zip(df["revenue"], df["prior"])]
    df["yoy_pct"] = [pct_change(c, b) for c, b in zip(df["revenue"], df["last_year"])]
    df["yoy_change"] = df["revenue"] - df["last_year"]
    total_change = df["yoy_change"].sum()
    # contribution to growth: what share of the total YoY change came from this row
    df["growth_contribution_pct"] = (df["yoy_change"] / total_change * 100) if total_change else np.nan
    df["share_pct"] = df["revenue"] / df["revenue"].sum() * 100
    if with_budget and by in ("segment", "product"):
        bud = prorate_monthly(model["cube"], p.current, ["budget_revenue"]).groupby(by)["budget_revenue"].sum()
        # include rows that have a budget but no revenue yet (a $0 actual is news)
        df = df.reindex(df.index.union(bud.index)).fillna({"revenue": 0.0, "prior": 0.0,
                                                           "last_year": 0.0, "yoy_change": 0.0})
        df["share_pct"] = df["revenue"] / df["revenue"].sum() * 100 if df["revenue"].sum() else 0.0
        df["budget"] = bud.reindex(df.index).fillna(0.0)
        df["vs_budget"] = df["revenue"] - df["budget"]
        df["vs_budget_pct"] = [pct_change(c, b) for c, b in zip(df["revenue"], df["budget"])]
    return df.sort_values("revenue", ascending=False).reset_index().rename(columns={"index": by})


def monthly_trend(model: dict, as_of: pd.Timestamp, months: int = 18) -> pd.DataFrame:
    """Monthly transaction revenue vs budget vs ledger, up to the as-of month."""
    cube = model["cube"]
    last_month = as_of.to_period("M").to_timestamp()
    t = (cube[cube["month"] <= last_month].groupby("month")
            [["txn_revenue", "budget_revenue", "actual_revenue", "budget_expense", "actual_expense",
              "volume_count", "volume_value"]].sum().tail(months).reset_index())
    t["vs_budget_pct"] = (t["txn_revenue"] / t["budget_revenue"] - 1) * 100
    t["mom_pct"] = t["txn_revenue"].pct_change() * 100
    t["margin_pct"] = (t["txn_revenue"] - t["actual_expense"]) / t["txn_revenue"] * 100
    t["is_partial"] = (t["month"] == last_month) & (not as_of.is_month_end)
    return t


def pipeline_metrics(pipe: pd.DataFrame, p: ReportingPeriod) -> tuple[dict, pd.DataFrame, pd.DataFrame]:
    """Open pipeline snapshot as of the as-of date + deals closed inside each window."""
    created = pipe[pipe["created_date"] <= p.as_of]
    open_ = created[created["stage"].isin(OPEN_STAGES)]

    def closed(w):
        c = pipe[(pipe["close_date"] >= w.start) & (pipe["close_date"] <= w.end)]
        won, lost = c[c["stage"] == "Won"], c[c["stage"] == "Lost"]
        return {"won_n": len(won), "lost_n": len(lost), "won_value": won["expected_revenue"].sum(),
                "win_rate": safe_div(len(won) * 100.0, len(won) + len(lost)),
                "avg_deal": won["expected_revenue"].mean() if len(won) else None}

    cur, prior, ly = closed(p.current), closed(p.prior), closed(p.last_year)
    stage_tbl = (open_.groupby("stage")["expected_revenue"].agg(["count", "sum"])
                       .reindex(OPEN_STAGES).fillna(0))
    stage_tbl.loc["Won"] = [cur["won_n"], cur["won_value"]]
    stage_tbl.loc["Lost"] = [cur["lost_n"],
                             pipe[(pipe["close_date"].between(p.current.start, p.current.end))
                                  & (pipe["stage"] == "Lost")]["expected_revenue"].sum()]
    stage_tbl = stage_tbl.reset_index().rename(columns={"count": "opportunities", "sum": "value"})
    stage_tbl["probability"] = stage_tbl["stage"].map(STAGE_PROBABILITY)
    stage_tbl["weighted_value"] = stage_tbl["value"] * stage_tbl["probability"]

    by_product = (open_.assign(weighted=open_["expected_revenue"] * open_["stage"].map(STAGE_PROBABILITY))
                       .groupby("product")[["expected_revenue", "weighted"]].sum()
                       .sort_values("weighted", ascending=False).reset_index()
                       .rename(columns={"expected_revenue": "open_value", "weighted": "weighted_value"}))
    summary = {"open_value": float(open_["expected_revenue"].sum()), "open_n": len(open_),
               "weighted_value": float(stage_tbl["weighted_value"].sum()),
               "current": cur, "prior": prior, "last_year": ly}
    return summary, stage_tbl, by_product


# ----------------------------------------------------------------------------------
# Main entry point
# ----------------------------------------------------------------------------------
def compute_metrics(model: dict, p: ReportingPeriod, cfg: dict,
                    engine: Engine | None = None) -> Metrics:
    tol = cfg["kpis"]["budget_tolerance_pct"]
    txn, cube, clients = model["txn"], model["cube"], model["clients"]
    m = Metrics(period=p)
    W = {"cur": p.current, "prior": p.prior, "ly": p.last_year}
    tx = {k: in_window(txn, w) for k, w in W.items()}

    def tot(k, col="fee_revenue"):
        return float(tx[k][col].sum())

    def bud(w, col):
        return budget_in_window(cube, w, col)

    # --- revenue
    rev = {k: tot(k) for k in W}
    rev_budget = bud(p.current, "budget_revenue")
    K = lambda *a, **kw: m.kpis.append(make_kpi(*a, tolerance=tol, **kw))
    K("REV", "Total fee revenue", "$", rev["cur"], rev["prior"], rev["ly"], rev_budget)
    K("REV_VAR", "Revenue variance vs budget", "$", rev["cur"] - rev_budget)
    K("REV_POP", f"Revenue growth {p.pop_label}", "%", pct_change(rev["cur"], rev["prior"]))
    K("REV_YOY", "Revenue growth YoY", "%", pct_change(rev["cur"], rev["ly"]))
    # --- volumes
    K("VOL_N", "Payment volume (count)", "#", tot("cur", "volume_count"),
      tot("prior", "volume_count"), tot("ly", "volume_count"))
    K("VOL_V", "Payment volume (value)", "$", tot("cur", "volume_value"),
      tot("prior", "volume_value"), tot("ly", "volume_value"))
    # --- clients
    active = {k: tx[k]["client_id"].nunique() for k in W}
    K("ACTIVE", "Active clients", "#", active["cur"], active["prior"], active["ly"])
    new = {k: int(clients["onboard_date"].between(w.start, w.end).sum()) for k, w in W.items()}
    K("NEW_CLIENTS", "New clients onboarded", "#", new["cur"], new["prior"], new["ly"])
    arpc = {k: safe_div(rev[k], active[k]) for k in W}
    K("ARPC", "Revenue per active client", "$", arpc["cur"], arpc["prior"], arpc["ly"])
    # --- pipeline
    pipe_sum, stage_tbl, pipe_by_product = pipeline_metrics(model["pipeline"], p)
    K("PIPE_OPEN", "Open pipeline value", "$", pipe_sum["open_value"])
    K("PIPE_WEIGHTED", "Weighted pipeline value", "$", pipe_sum["weighted_value"])
    pc, pp_, pl = pipe_sum["current"], pipe_sum["prior"], pipe_sum["last_year"]
    K("WIN_RATE", "Win rate (closed deals)", "%", pc["win_rate"], pp_["win_rate"], pl["win_rate"])
    K("AVG_DEAL", "Average won deal size", "$", pc["avg_deal"], pp_["avg_deal"], pl["avg_deal"])
    # --- expense & margin (finance file, pro-rated by days for part-months)
    exp = {k: bud(w, "actual_expense") for k, w in W.items()}
    exp_budget = bud(p.current, "budget_expense")
    K("EXPENSE", "Operating expense", "$", exp["cur"], exp["prior"], exp["ly"], exp_budget,
      higher_is_better=False)
    margin = {k: safe_div((rev[k] - exp[k]) * 100, rev[k]) for k in W}
    budget_margin = safe_div((rev_budget - exp_budget) * 100, rev_budget)
    K("MARGIN", "Operating margin", "%", margin["cur"], margin["prior"], margin["ly"], budget_margin)
    # --- concentration
    top_n = cfg["kpis"]["top_n_clients"]
    top_share = tx["cur"].groupby("client_id")["fee_revenue"].sum().nlargest(top_n).sum()
    K("TOP10_SHARE", f"Top-{top_n} client revenue share", "%", safe_div(top_share * 100, rev["cur"]),
      higher_is_better=False)

    # --- tables
    seg = breakdown(model, p, "segment")
    prod = breakdown(model, p, "product")
    reg = breakdown(model, p, "region", with_budget=False)
    m.tables.update({
        "by_segment": seg, "by_product": prod, "by_region": reg,
        "trend": monthly_trend(model, p.as_of),
        "pipeline_stage": stage_tbl, "pipeline_by_product": pipe_by_product,
        "seg_prod_matrix": (in_window(txn, p.current)
                            .pivot_table(index="segment", columns="product", values="fee_revenue",
                                         aggfunc="sum", fill_value=0.0)),
    })
    if engine is not None:
        m.tables.update(sql_marts(engine, p, top_n))
    else:   # pandas fallback (used in unit tests without a database)
        m.tables["top_clients"] = (tx["cur"].groupby(["client_id", "client_name", "segment"])
                                   ["fee_revenue"].sum().nlargest(top_n).reset_index()
                                   .rename(columns={"fee_revenue": "revenue"}))

    m.facts = build_facts(m, seg, prod, reg)
    log.info("Computed %d KPIs for %s", len(m.kpis), p.name)
    return m


def sql_marts(engine: Engine, p: ReportingPeriod, top_n: int) -> dict[str, pd.DataFrame]:
    """Tables produced by the analytical SQL in /sql (run on the curated layer)."""
    s, e = p.current.s()
    ps, pe = p.prior.s()
    ys, ye = p.last_year.s()
    trend_start = (p.as_of.to_period("M").to_timestamp() - pd.DateOffset(months=17)).strftime("%Y-%m-%d")
    return {
        "top_clients": run_sql(engine, "top_clients", start=s, end=e, prev_start=ps,
                               prev_end=pe, top_n=top_n),
        "mom_growth_sql": run_sql(engine, "revenue_mom_growth", end=e),
        "region_month": run_sql(engine, "region_month_revenue", start=trend_start, end=e),
        "seg_prod_sql": run_sql(engine, "segment_product_period", start=s, end=e,
                                prev_start=ys, prev_end=ye),
        "new_clients_sql": run_sql(engine, "new_clients_by_month", start=trend_start, end=e),
        "monthly_seg_prod_sql": run_sql(engine, "monthly_revenue_by_segment_product", end=e),
    }


def build_facts(m: Metrics, seg: pd.DataFrame, prod: pd.DataFrame, reg: pd.DataFrame) -> dict:
    """Plain-English-ready facts: who drove growth, who missed budget, etc."""
    rev = m.kpi("REV")
    f = {"period_name": m.period.name, "pop_label": m.period.pop_label}
    growing = prod[prod["yoy_change"] > 0]
    if not growing.empty and rev["last_year"]:
        top = prod.sort_values("yoy_change", ascending=False).iloc[0]
        f["growth_driver_product"] = top["product"]
        f["growth_driver_yoy_pct"] = top["yoy_pct"]
        f["growth_driver_contribution_pct"] = top["growth_contribution_pct"]
        f["growth_driver_yoy_change"] = top["yoy_change"]
    for name, df, key in [("product", prod, "product"), ("segment", seg, "segment")]:
        if "vs_budget" in df and not df.empty:
            best = df.sort_values("vs_budget", ascending=False).iloc[0]
            worst = df.sort_values("vs_budget").iloc[0]
            f[f"best_{name}_vs_budget"] = best[key]
            f[f"best_{name}_vs_budget_amt"] = best["vs_budget"]
            f[f"best_{name}_vs_budget_pct"] = best["vs_budget_pct"]
            f[f"worst_{name}_vs_budget"] = worst[key]
            f[f"worst_{name}_vs_budget_amt"] = worst["vs_budget"]
            f[f"worst_{name}_vs_budget_pct"] = worst["vs_budget_pct"]
    if not reg.empty:
        top_reg = reg.iloc[0]
        f["top_region"], f["top_region_share_pct"] = top_reg["region"], top_reg["share_pct"]
    pipe = m.tables["pipeline_by_product"]
    if not pipe.empty:
        f["top_pipeline_product"] = pipe.iloc[0]["product"]
        f["top_pipeline_product_weighted"] = pipe.iloc[0]["weighted_value"]
    # numpy floats -> plain Python floats so the facts serialise cleanly to JSON
    return {k: (float(v) if isinstance(v, (np.floating, np.integer)) else v) for k, v in f.items()}
