"""
generate_data.py — builds ALL synthetic source data for the project.

    python generate_data.py            # create/refresh the 3 sources (+ tracker if missing)
    python generate_data.py --reset-tracker   # also overwrite data/action_tracker.xlsx

Three sources, three formats (just like a real bank, where data lives in many places):
  1. payments.db (SQLite)        -> clients, transactions   (the "core payments system")
  2. sales_pipeline.csv          -> CRM opportunity export  (the "sales system")
  3. finance_budget.xlsx         -> budget & ledger actuals (the "finance team's file")
Plus data/action_tracker.xlsx    -> workstream / action items (the analyst's tracker)

How it works (important for reconciliation):
  Step A: generate CLEAN transactions.
  Step B: build the finance ledger (actual_revenue) from the clean transactions, so the
          two sources agree...
  Step C: ...except ONE month x segment that we deliberately mis-state by ~3% (a WARN).
  Step D: inject realistic data-quality issues into the raw sources (duplicates, nulls,
          negative values, bad dates, orphan IDs, outliers) for validation.py to catch.

All names are generated from neutral word lists. NO real banks, clients or people.
"""
from __future__ import annotations

import argparse
import logging

import numpy as np
import pandas as pd

from src.config import load_config, path_from_config
from src.db import describe_engine, get_engine

log = logging.getLogger("generate_data")

# ----------------------------------------------------------------------------------
# Reference lists (all synthetic)
# ----------------------------------------------------------------------------------
SEGMENTS = ["Middle Market", "Corporate", "Commercial Real Estate", "Business Banking"]
SEGMENT_WEIGHTS = [0.35, 0.15, 0.15, 0.35]          # share of client count
SEGMENT_SIZE = {"Corporate": 2.2, "Middle Market": 1.0,   # relative client size
                "Commercial Real Estate": 0.85, "Business Banking": 0.35}

REGIONS = ["North", "South", "East", "West", "International"]
REGION_WEIGHTS = [0.24, 0.22, 0.24, 0.20, 0.10]

INDUSTRIES = ["Manufacturing", "Healthcare", "Technology", "Logistics", "Retail",
              "Construction", "Professional Services", "Hospitality", "Energy",
              "Agriculture", "Real Estate", "Wholesale Trade"]

PRODUCTS = ["ACH", "Wires", "Real-Time Payments", "Commercial Cards",
            "FX Payments", "Liquidity Services"]

# Product economics per transaction batch:
#   mean item count, mean ticket size ($), fee per item ($), ad-valorem fee (basis points)
PRODUCT_ECON = {
    "ACH":                (3000, 4_000,     0.25, 0.2),
    "Wires":              (120,  250_000,  18.0,  0.3),
    "Real-Time Payments": (1500, 3_000,     0.60, 1.0),
    "Commercial Cards":   (800,  1_200,     0.00, 40.0),
    "FX Payments":        (60,   150_000,  10.0,  4.0),
    "Liquidity Services": (20,   2_000_000, 25.0, 0.8),
}
# Product mix (share of transaction rows) at the START and END of the 18 months.
# Real-Time Payments grows fast; Wires and ACH lose share — that's our storyline.
MIX_START = {"ACH": 0.30, "Wires": 0.16, "Real-Time Payments": 0.08,
             "Commercial Cards": 0.20, "FX Payments": 0.14, "Liquidity Services": 0.12}
MIX_END = {"ACH": 0.26, "Wires": 0.13, "Real-Time Payments": 0.20,
           "Commercial Cards": 0.19, "FX Payments": 0.12, "Liquidity Services": 0.10}

# Budget assumptions (monthly plan growth per product) — the plan was set a year ago,
# so some products beat it (RTP) and some miss it (Wires, Business Banking).
PLAN_GROWTH = {"ACH": 0.001, "Wires": 0.010, "Real-Time Payments": 0.040,
               "Commercial Cards": 0.004, "FX Payments": 0.006, "Liquidity Services": 0.003}
SEGMENT_PLAN_UPLIFT = {"Middle Market": 1.00, "Corporate": 0.98,
                       "Commercial Real Estate": 1.01, "Business Banking": 1.06}
EXPENSE_RATIO = {"ACH": 0.52, "Wires": 0.45, "Real-Time Payments": 0.62,
                 "Commercial Cards": 0.58, "FX Payments": 0.40, "Liquidity Services": 0.35}

NAME_A = ["Cedar", "Summit", "Harbor", "Granite", "Bluewater", "Ironwood", "Maple",
          "Silverline", "Redstone", "Clearview", "Northgate", "Pinecrest", "Oakmont",
          "Brightpath", "Riverbend", "Stonebridge", "Westfield", "Lakeshore", "Highland",
          "Evergreen", "Copperleaf", "Sunrise", "Meridian", "Crestline", "Fairhaven"]
NAME_B = ["Logistics", "Foods", "Health Partners", "Builders", "Systems", "Holdings",
          "Manufacturing", "Distribution", "Properties", "Energy", "Services", "Labs",
          "Supply Co", "Hospitality Group", "Retail Group", "Industries", "Farms",
          "Medical Group", "Technologies", "Trading"]
NAME_C = ["Inc.", "LLC", "Corp.", "Ltd.", "Group", "Partners", "Co."]

FIRST = ["Alex", "Jordan", "Priya", "Marcus", "Elena", "Sam", "Wei", "Fatima", "Daniel",
         "Grace", "Omar", "Hannah", "Ravi", "Lucia", "Tom", "Aisha", "Ben", "Nina"]
LAST = ["Rivera", "Chen", "Patel", "Okafor", "Novak", "Hughes", "Kim", "Silva",
        "Brennan", "Iyer", "Moreau", "Larsen", "Adeyemi", "Walsh", "Sato", "Kowalski"]


def person(rng: np.random.Generator) -> str:
    return f"{rng.choice(FIRST)} {rng.choice(LAST)}"


# ----------------------------------------------------------------------------------
# 1. Clients
# ----------------------------------------------------------------------------------
def make_clients(rng: np.random.Generator, n: int, start: pd.Timestamp,
                 end: pd.Timestamp) -> pd.DataFrame:
    rms = sorted({person(rng) for _ in range(40)})[:14]       # 14 relationship managers
    names: set[str] = set()
    while len(names) < n:                                      # unique company names
        names.add(f"{rng.choice(NAME_A)} {rng.choice(NAME_B)} {rng.choice(NAME_C)}")

    # 75% of clients existed before the window; 25% onboard during it (new-client KPI)
    existing = rng.random(n) < 0.75
    days_before = rng.integers(60, 3650, n)
    days_into = rng.integers(0, (end - start).days, n)
    onboard = np.where(existing,
                       (start - pd.to_timedelta(days_before, "D")).values,
                       (start + pd.to_timedelta(days_into, "D")).values)

    df = pd.DataFrame({
        "client_id": [f"C{i:05d}" for i in range(1, n + 1)],
        "client_name": sorted(names),
        "segment": rng.choice(SEGMENTS, n, p=SEGMENT_WEIGHTS),
        "region": rng.choice(REGIONS, n, p=REGION_WEIGHTS),
        "industry": rng.choice(INDUSTRIES, n),
        "onboard_date": pd.to_datetime(onboard).strftime("%Y-%m-%d"),
        "relationship_manager": rng.choice(rms, n),
    })
    rng.shuffle(df["client_name"].values)  # names shouldn't be alphabetical by ID
    return df


# ----------------------------------------------------------------------------------
# 2. Transactions (clean)
# ----------------------------------------------------------------------------------
def make_transactions(rng: np.random.Generator, clients: pd.DataFrame, n_total: int,
                      months: pd.DatetimeIndex) -> pd.DataFrame:
    """Generate ~n_total clean transaction rows spread over the months with growth."""
    n_months = len(months)
    # Business grows ~1.1% a month, with a December peak and a January dip.
    growth = np.array([1.011 ** i for i in range(n_months)])
    season = np.array([{12: 1.07, 1: 0.95, 3: 1.03, 6: 1.02, 9: 1.03}.get(m.month, 1.0)
                       for m in months])
    weights = growth * season
    rows_per_month = np.round(weights / weights.sum() * n_total).astype(int)
    rows_per_month[-1] += n_total - rows_per_month.sum()       # make it exactly n_total

    # Each client gets a persistent "size" (big clients transact more and bigger).
    size = clients["segment"].map(SEGMENT_SIZE).to_numpy() * rng.lognormal(0, 0.45, len(clients))
    onboard = pd.to_datetime(clients["onboard_date"]).to_numpy()

    frames = []
    for i, (month_start, n_rows) in enumerate(zip(months, rows_per_month)):
        month_end = month_start + pd.offsets.MonthEnd(0)
        active = onboard <= month_end.to_datetime64()          # only onboarded clients
        idx = np.flatnonzero(active)
        p = size[idx] / size[idx].sum()
        client_idx = rng.choice(idx, n_rows, p=p)

        t = i / (n_months - 1)                                 # 0 -> 1 across window
        mix = np.array([MIX_START[pr] + t * (MIX_END[pr] - MIX_START[pr]) for pr in PRODUCTS])
        products = rng.choice(PRODUCTS, n_rows, p=mix / mix.sum())

        days = rng.integers(0, month_end.day, n_rows)
        dates = month_start + pd.to_timedelta(days, "D")
        dates = np.maximum(dates.to_numpy(), onboard[client_idx])   # not before onboarding

        econ = np.array([PRODUCT_ECON[p] for p in products])
        client_scale = np.sqrt(size[client_idx])
        count = np.maximum(1, np.round(econ[:, 0] * client_scale * rng.lognormal(0, 0.35, n_rows)))
        value = count * econ[:, 1] * rng.lognormal(0, 0.30, n_rows)
        fee = count * econ[:, 2] + value * econ[:, 3] / 10_000

        frames.append(pd.DataFrame({
            "client_id": clients["client_id"].to_numpy()[client_idx],
            "txn_date": pd.to_datetime(dates).strftime("%Y-%m-%d"),
            "product": products,
            "volume_count": count.astype(int),
            "volume_value": value.round(2),
            "fee_revenue": fee.round(2),
        }))

    tx = pd.concat(frames, ignore_index=True).sort_values(["txn_date", "client_id"])
    tx.insert(0, "txn_id", [f"T{i:07d}" for i in range(1, len(tx) + 1)])
    return tx.reset_index(drop=True)


def add_outliers(rng: np.random.Generator, tx: pd.DataFrame, n: int = 5) -> list[str]:
    """Make a few fees ~60x the product median (looks like a pricing/keying error).
    These stay in the data (and in the ledger) — validation should FLAG them, not drop them."""
    idx = rng.choice(tx.index, n, replace=False)
    medians = tx.groupby("product")["fee_revenue"].median()
    tx.loc[idx, "fee_revenue"] = (tx.loc[idx, "product"].map(medians) * 60).round(2)
    return tx.loc[idx, "txn_id"].tolist()


# ----------------------------------------------------------------------------------
# 3. Finance file: budget + ledger actuals
# ----------------------------------------------------------------------------------
def make_finance(rng: np.random.Generator, tx: pd.DataFrame, clients: pd.DataFrame,
                 months: pd.DatetimeIndex) -> tuple[pd.DataFrame, dict]:
    seg = tx.merge(clients[["client_id", "segment"]], on="client_id")
    seg["month"] = seg["txn_date"].str[:7] + "-01"
    actual = (seg.groupby(["month", "segment", "product"])["fee_revenue"].sum()
                 .rename("actual_revenue").reset_index())

    # Budget = baseline (avg of first 3 months) grown at the PLAN rate, with a seasonal
    # pattern the planners expected, a segment uplift, and some planning noise.
    first3 = actual[actual["month"] < months[3].strftime("%Y-%m-%d")]
    baseline = first3.groupby(["segment", "product"])["actual_revenue"].mean()

    rows = []
    for i, m in enumerate(months):
        season = {12: 1.05, 1: 0.97}.get(m.month, 1.0)
        for (segment, product), base in baseline.items():
            budget = (base * (1 + PLAN_GROWTH[product]) ** i * season
                      * SEGMENT_PLAN_UPLIFT[segment] * rng.normal(1.0, 0.02))
            rows.append({"month": m.strftime("%Y-%m-%d"), "segment": segment,
                         "product": product, "budget_revenue": round(budget, 2)})
    fin = pd.DataFrame(rows).merge(actual, on=["month", "segment", "product"], how="left")
    fin["actual_revenue"] = fin["actual_revenue"].fillna(0).round(0)   # ledger books whole $

    ratio = fin["product"].map(EXPENSE_RATIO)
    fin["budget_expense"] = (fin["budget_revenue"] * ratio).round(2)
    # Actual expenses track actual revenue; RTP has a tech-cost overrun in recent months.
    overrun = np.where((fin["product"] == "Real-Time Payments") & (fin["month"] >= "2026-07-01"),
                       1.12, 1.0)
    fin["actual_expense"] = (fin["actual_revenue"] * ratio * overrun
                             * rng.normal(1.0, 0.03, len(fin))).round(2)

    # ---- Deliberate reconciliation break: Nov-2026 Middle Market ledger overstated 3.2%
    break_info = {"month": "2026-11-01", "segment": "Middle Market", "overstatement_pct": 3.2}
    mask = (fin["month"] == break_info["month"]) & (fin["segment"] == break_info["segment"])
    fin.loc[mask, "actual_revenue"] = (fin.loc[mask, "actual_revenue"] * 1.032).round(0)

    cols = ["month", "segment", "product", "budget_revenue", "actual_revenue",
            "budget_expense", "actual_expense"]
    return fin[cols], break_info


# ----------------------------------------------------------------------------------
# 4. Sales pipeline
# ----------------------------------------------------------------------------------
def make_pipeline(rng: np.random.Generator, clients: pd.DataFrame, n: int,
                  start: pd.Timestamp, as_of: pd.Timestamp) -> pd.DataFrame:
    owners = sorted({person(rng) for _ in range(30)})[:10]
    created = start + pd.to_timedelta(rng.integers(0, (as_of - start).days, n), "D")
    product = rng.choice(PRODUCTS, n, p=[0.18, 0.12, 0.28, 0.16, 0.14, 0.12])
    base_rev = {"ACH": 60_000, "Wires": 90_000, "Real-Time Payments": 110_000,
                "Commercial Cards": 75_000, "FX Payments": 120_000, "Liquidity Services": 150_000}
    expected = np.array([base_rev[p] for p in product]) * rng.lognormal(0, 0.6, n)
    win_prob = {"Real-Time Payments": 0.62, "Commercial Cards": 0.50, "ACH": 0.48,
                "Liquidity Services": 0.45, "FX Payments": 0.40, "Wires": 0.35}

    stages, close = [], []
    for c, p in zip(created, product):
        cycle = int(rng.integers(30, 150))                     # sales cycle in days
        close_dt = c + pd.Timedelta(days=cycle)
        if close_dt <= as_of:                                  # deal has closed
            stages.append("Won" if rng.random() < win_prob[p] else "Lost")
        else:                                                  # still open
            stages.append(rng.choice(["Prospect", "Proposal", "Negotiation"], p=[0.4, 0.35, 0.25]))
        close.append(close_dt)

    return pd.DataFrame({
        "opportunity_id": [f"OPP{i:05d}" for i in range(1, n + 1)],
        "client_id": rng.choice(clients["client_id"], n),
        "product": product,
        "stage": stages,
        "expected_revenue": expected.round(-2),
        "created_date": pd.to_datetime(created).strftime("%Y-%m-%d"),
        "close_date": pd.to_datetime(close).strftime("%Y-%m-%d"),
        "sales_owner": rng.choice(owners, n),
    })


# ----------------------------------------------------------------------------------
# 5. Inject data-quality issues (so validation.py has something to find)
# ----------------------------------------------------------------------------------
def inject_issues(rng: np.random.Generator, clients: pd.DataFrame, tx: pd.DataFrame,
                  pipe: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, dict]:
    """Issues are ADDED as extra bad rows, so cleaning them away restores the clean data
    that the finance ledger was built from (reconciliation then isolates the real break)."""
    def sample(df, k):
        return df.loc[rng.choice(df.index, k, replace=False)].copy()

    next_id = len(tx) + 1
    def new_ids(k):
        nonlocal next_id
        ids = [f"T{i:07d}" for i in range(next_id, next_id + k)]
        next_id += k
        return ids

    bad = []
    dups = sample(tx, 25); bad.append(dups)                               # exact duplicates
    nulls = sample(tx, 15); nulls["txn_id"] = new_ids(15); nulls["client_id"] = None; bad.append(nulls)
    nullp = sample(tx, 10); nullp["txn_id"] = new_ids(10); nullp["product"] = None; bad.append(nullp)
    neg = sample(tx, 12); neg["txn_id"] = new_ids(12); neg["fee_revenue"] *= -1; bad.append(neg)
    zero = sample(tx, 8); zero["txn_id"] = new_ids(8); zero["volume_value"] = 0.0; bad.append(zero)
    fut = sample(tx, 3); fut["txn_id"] = new_ids(3); fut["txn_date"] = "2027-01-15"; bad.append(fut)
    inv = sample(tx, 2); inv["txn_id"] = new_ids(2); inv["txn_date"] = ["2026-02-30", "2026-13-01"]; bad.append(inv)
    orph = sample(tx, 10); orph["txn_id"] = new_ids(10)
    orph["client_id"] = [f"C9{i:04d}" for i in range(10)]; bad.append(orph)  # not in clients table
    tx_raw = pd.concat([tx] + bad, ignore_index=True)
    tx_raw = tx_raw.sample(frac=1, random_state=7).reset_index(drop=True)  # shuffle

    # Clients: 2 duplicated records, 3 missing regions
    cl = clients.copy()
    cl.loc[rng.choice(cl.index, 3, replace=False), "region"] = None
    cl_raw = pd.concat([cl, cl.sample(2, random_state=3)], ignore_index=True)

    # Pipeline: 5 duplicate opportunities, 6 missing expected_revenue, 3 close < created
    pp = pipe.copy()
    pp.loc[rng.choice(pp.index, 6, replace=False), "expected_revenue"] = np.nan
    flip = rng.choice(pp.index, 3, replace=False)
    pp.loc[flip, "close_date"] = (pd.to_datetime(pp.loc[flip, "created_date"])
                                  - pd.Timedelta(days=10)).dt.strftime("%Y-%m-%d")
    pp_raw = pd.concat([pp, pp.sample(5, random_state=5)], ignore_index=True)

    summary = {"txn_duplicates": 25, "txn_null_client": 15, "txn_null_product": 10,
               "txn_negative_fee": 12, "txn_zero_value": 8, "txn_future_date": 3,
               "txn_invalid_date": 2, "txn_orphan_client": 10, "client_duplicates": 2,
               "client_null_region": 3, "pipeline_duplicates": 5,
               "pipeline_null_revenue": 6, "pipeline_close_before_created": 3}
    return cl_raw, tx_raw, pp_raw, summary


# ----------------------------------------------------------------------------------
# 6. Action tracker (seed file — afterwards the analyst maintains it by hand)
# ----------------------------------------------------------------------------------
def make_tracker(as_of: pd.Timestamp) -> pd.DataFrame:
    d = lambda offset: (as_of + pd.Timedelta(days=offset)).strftime("%Y-%m-%d")
    items = [
        # task, owner, workstream, due offset, status, priority, last_update offset
        ("Investigate Nov Middle Market ledger vs transaction variance", "Priya Iyer", "Data Quality", 3, "In Progress", "High", -1),
        ("Automate weekly payments KPI pack", "Alex Rivera", "Reporting Automation", -5, "Complete", "High", -6),
        ("Refresh RTP pricing benchmark", "Marcus Okafor", "Pricing Review", -4, "In Progress", "High", -9),
        ("Wires volume decline deep-dive for QBR", "Elena Novak", "Wires Retention", 2, "Not Started", "High", -12),
        ("Build Business Banking onboarding funnel report", "Sam Hughes", "Client Onboarding", 12, "In Progress", "Medium", -3),
        ("Validate FY27 budget submissions by segment", "Grace Walsh", "Budget Planning", 18, "Not Started", "High", -2),
        ("Document KPI definitions in data dictionary", "Alex Rivera", "Reporting Automation", -10, "Complete", "Medium", -11),
        ("Close out duplicate opportunity records in CRM", "Omar Adeyemi", "Data Quality", -2, "Blocked", "Medium", -8),
        ("RTP tech-cost overrun: vendor invoice review", "Hannah Kim", "Expense Management", 1, "In Progress", "High", -4),
        ("Cross-sell Commercial Cards to top 20 MM clients", "Ravi Patel", "Card Growth", 25, "In Progress", "Medium", -5),
        ("Leadership QBR deck dry-run", "Priya Iyer", "Leadership Reporting", 6, "Not Started", "High", -1),
        ("Liquidity Services pipeline hygiene review", "Lucia Silva", "Pipeline Management", -7, "In Progress", "Low", -14),
        ("FX Payments margin analysis", "Tom Brennan", "Pricing Review", 9, "Not Started", "Medium", -6),
        ("Quarterly access recertification for reporting DB", "Ben Larsen", "Governance", -1, "Not Started", "High", -20),
        ("Set up Task Scheduler for weekly report", "Alex Rivera", "Reporting Automation", 4, "In Progress", "Medium", -2),
        ("Update RM territory mapping (West region)", "Nina Moreau", "Data Quality", 30, "Not Started", "Low", -3),
        ("GenAI commentary pilot: analyst review feedback", "Wei Chen", "Reporting Automation", 5, "In Progress", "Medium", -1),
        ("CRE segment fee waiver review", "Daniel Sato", "Pricing Review", -12, "Complete", "Low", -13),
    ]
    return pd.DataFrame([{"task": t, "owner": o, "workstream": w, "due_date": d(du),
                          "status": s, "priority": p, "last_update": d(lu)}
                         for t, o, w, du, s, p, lu in items])


# ----------------------------------------------------------------------------------
# Main
# ----------------------------------------------------------------------------------
def main(reset_tracker: bool = False) -> dict:
    cfg = load_config()
    gen = cfg["data_generation"]
    rng = np.random.default_rng(gen["seed"])

    start = pd.Timestamp(gen["start_month"])
    months = pd.date_range(start, periods=gen["months"], freq="MS")
    end = months[-1] + pd.offsets.MonthEnd(0)
    as_of = pd.Timestamp(cfg["default_as_of"])

    log.info("Generating synthetic data %s -> %s", start.date(), end.date())
    clients = make_clients(rng, gen["n_clients"], start, end)
    tx = make_transactions(rng, clients, gen["n_transactions"], months)
    outlier_ids = add_outliers(rng, tx)
    finance, break_info = make_finance(rng, tx, clients, months)   # built from CLEAN data
    pipeline = make_pipeline(rng, clients, gen["n_opportunities"], start, as_of)
    clients_raw, tx_raw, pipe_raw, issues = inject_issues(rng, clients, tx, pipeline)

    # ---- write source 1: database (SQLite by default)
    engine = get_engine(cfg)
    with engine.begin() as conn:
        clients_raw.to_sql("clients", conn, if_exists="replace", index=False)
        tx_raw.to_sql("transactions", conn, if_exists="replace", index=False)
    log.info("Wrote clients (%d) and transactions (%d) to %s",
             len(clients_raw), len(tx_raw), describe_engine(engine))

    # ---- write source 2: CSV, source 3: Excel
    pipe_raw.to_csv(path_from_config(cfg, "pipeline_csv"), index=False)
    with pd.ExcelWriter(path_from_config(cfg, "finance_xlsx"), engine="openpyxl") as xw:
        finance.to_excel(xw, sheet_name="budget_vs_actual", index=False)
        pd.DataFrame({"note": [cfg["project"]["disclaimer"],
                               "actual_revenue = general-ledger booked fee revenue (whole $)",
                               "Grain: month x segment x product"]}
                     ).to_excel(xw, sheet_name="README", index=False)

    tracker_path = path_from_config(cfg, "tracker_xlsx")
    if reset_tracker or not tracker_path.exists():
        make_tracker(as_of).to_excel(tracker_path, index=False, sheet_name="actions")
        log.info("Wrote action tracker -> %s", tracker_path)

    # ---- source 4 (v2): invoice lines for the invoice audit, from the RAW transactions.
    # Uses its own seed, so everything above is byte-for-byte unchanged.
    from payaudit.config import audit_paths, load_audit_config
    from payaudit.invoices import write_invoice_lines
    acfg = load_audit_config()
    invoice_info = write_invoice_lines(tx_raw, acfg, audit_paths(acfg).invoice_csv,
                                       set(clients_raw["client_id"].dropna().astype(str)))

    summary = {"clients": len(clients_raw), "transactions": len(tx_raw),
               "pipeline": len(pipe_raw), "finance_rows": len(finance),
               "injected_issues": issues, "outlier_txn_ids": outlier_ids,
               "reconciliation_break": break_info,
               "invoice_lines": {k: v for k, v in invoice_info.items() if k != "rate_line_ids"}}
    log.info("Injected issues: %s", issues)
    log.info("Reconciliation break: %s", break_info)
    return summary


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    parser = argparse.ArgumentParser(description="Generate synthetic payments data.")
    parser.add_argument("--reset-tracker", action="store_true",
                        help="overwrite data/action_tracker.xlsx with the seed version")
    args = parser.parse_args()
    main(reset_tracker=args.reset_tracker)
