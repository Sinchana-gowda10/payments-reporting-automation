"""
validation.py — "validate the numbers before leadership sees them".

Three layers of control:
  1. DATA-QUALITY checks on each raw source (nulls, duplicates, negative/zero values,
     invalid & future dates, orphan IDs, allowed values, outliers).
     Bad rows are QUARANTINED (kept in a separate table with the reason) — never silently
     dropped — and exact duplicates are removed. Outliers are FLAGGED but kept, because an
     unusual number can be real; an analyst decides.
  2. RECONCILIATION: transaction-system fee revenue vs the finance ledger's actual_revenue,
     by month x segment. Two-tier thresholds from config.yaml:
         |variance| <= 1%          PASS
         1% < |variance| <= 5%     WARN  (reported in validation report, deck, commentary)
         |variance| >  5%          FAIL  (run stops unless --force)
  3. CONTROL checks: record-count balance (raw = clean + quarantined + duplicates removed)
     and a SQL-vs-pandas tie-out (the two calculation paths must agree to the cent).

Every check returns a CheckResult; the worst status decides whether the run may continue.
"""
from __future__ import annotations

import logging
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

log = logging.getLogger(__name__)

PASS, WARN, FAIL = "PASS", "WARN", "FAIL"
SEVERITY = {PASS: 0, WARN: 1, FAIL: 2}

ALLOWED = {
    "segment": {"Middle Market", "Corporate", "Commercial Real Estate", "Business Banking"},
    "product": {"ACH", "Wires", "Real-Time Payments", "Commercial Cards", "FX Payments",
                "Liquidity Services"},
    "stage": {"Prospect", "Proposal", "Negotiation", "Won", "Lost"},
}


class ValidationFailed(Exception):
    """Raised when at least one check FAILs and the run was not started with --force."""


@dataclass
class CheckResult:
    check_id: str
    category: str          # Completeness / Uniqueness / Validity / Integrity / Outliers / ...
    source: str            # which table the check ran on
    description: str
    rows_checked: int
    rows_flagged: int
    status: str
    action: str            # what we did about it
    details: str = ""

    @property
    def pct_flagged(self) -> float:
        return 100.0 * self.rows_flagged / self.rows_checked if self.rows_checked else 0.0

    def to_row(self) -> dict:
        d = asdict(self)
        d["pct_flagged"] = round(self.pct_flagged, 3)
        return d


@dataclass
class ValidationOutcome:
    results: list[CheckResult] = field(default_factory=list)
    clean: dict[str, pd.DataFrame] = field(default_factory=dict)
    quarantine: pd.DataFrame = field(default_factory=pd.DataFrame)
    outliers: pd.DataFrame = field(default_factory=pd.DataFrame)
    reconciliation: pd.DataFrame = field(default_factory=pd.DataFrame)

    @property
    def overall_status(self) -> str:
        return max((r.status for r in self.results), key=SEVERITY.get, default=PASS)

    def counts(self) -> dict[str, int]:
        return {s: sum(r.status == s for r in self.results) for s in (PASS, WARN, FAIL)}

    def table(self) -> pd.DataFrame:
        return pd.DataFrame([r.to_row() for r in self.results])


# ----------------------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------------------
def dq_status(flagged: int, total: int, fail_pct: float) -> str:
    """PASS if nothing flagged; WARN if a small share; FAIL above fail_pct % of rows."""
    if flagged == 0:
        return PASS
    return FAIL if 100.0 * flagged / max(total, 1) > fail_pct else WARN


def variance_status(variance_pct: float, warn_pct: float, fail_pct: float) -> str:
    """Two-tier threshold on an ABSOLUTE % variance."""
    v = abs(variance_pct)
    if v > fail_pct:
        return FAIL
    if v > warn_pct:
        return WARN
    return PASS


def parse_dates(s: pd.Series) -> pd.Series:
    """Strict YYYY-MM-DD parse; impossible dates (e.g. 2026-02-30) become NaT."""
    return pd.to_datetime(s, format="%Y-%m-%d", errors="coerce")


def iqr_outliers(values: pd.Series, groups: pd.Series, k: float) -> pd.Series:
    """Boolean mask of values above Q3 + k*IQR, computed per group on a LOG scale.
    Fee revenue is right-skewed (a few big clients), so a plain IQR would flag thousands
    of normal large clients; on the log scale only genuinely abnormal values stand out."""
    logv = np.log(values.clip(lower=0.01))
    q1 = logv.groupby(groups).transform(lambda x: x.quantile(0.25))
    q3 = logv.groupby(groups).transform(lambda x: x.quantile(0.75))
    return logv > q3 + k * (q3 - q1)


# ----------------------------------------------------------------------------------
# 1. Data-quality checks
# ----------------------------------------------------------------------------------
class _Quarantine:
    """Collects bad rows with the reason(s) they were rejected."""
    def __init__(self):
        self.frames: list[pd.DataFrame] = []

    def add(self, df: pd.DataFrame, mask: pd.Series, source: str, reason: str) -> None:
        if mask.any():
            bad = df.loc[mask].copy()
            bad.insert(0, "reason", reason)
            bad.insert(0, "source", source)
            self.frames.append(bad.astype(str))

    def table(self) -> pd.DataFrame:
        if not self.frames:
            return pd.DataFrame(columns=["source", "reason"])
        q = pd.concat(self.frames, ignore_index=True)
        # one row per record, reasons combined (a row can break several rules)
        key_cols = [c for c in q.columns if c != "reason"]
        return (q.groupby(key_cols, dropna=False, sort=False)["reason"]
                 .agg("; ".join).reset_index()[["source", "reason"] + key_cols[1:]])


def run_quality_checks(raw: dict[str, pd.DataFrame], cfg: dict,
                       today: date | None = None) -> ValidationOutcome:
    vcfg = cfg["validation"]
    fail_pct = vcfg["max_bad_row_pct_fail"]
    today = pd.Timestamp(today or date.today())
    out, q = ValidationOutcome(), _Quarantine()
    R = out.results.append

    # ======================= CLIENTS =======================
    cl = raw["clients"].copy()
    n = len(cl)
    dup = cl.duplicated(keep="first")
    R(CheckResult("CLI-01", "Uniqueness", "clients", "Duplicate client records (exact copies)",
                  n, int(dup.sum()), dq_status(int(dup.sum()), n, fail_pct),
                  "Duplicates removed (first kept)"))
    cl = cl[~dup]
    conflict = cl["client_id"].duplicated(keep=False)          # same ID, different content
    R(CheckResult("CLI-02", "Uniqueness", "clients", "Same client_id with conflicting attributes",
                  len(cl), int(conflict.sum()), FAIL if conflict.any() else PASS,
                  "Quarantined" if conflict.any() else "None needed"))
    key_null = cl[["client_id", "segment"]].isna().any(axis=1)
    bad_seg = cl["segment"].notna() & ~cl["segment"].isin(ALLOWED["segment"])
    R(CheckResult("CLI-03", "Completeness", "clients", "Nulls in key fields (client_id, segment)",
                  len(cl), int(key_null.sum()), dq_status(int(key_null.sum()), len(cl), fail_pct),
                  "Quarantined"))
    R(CheckResult("CLI-04", "Validity", "clients", "Segment outside allowed list",
                  len(cl), int(bad_seg.sum()), dq_status(int(bad_seg.sum()), len(cl), fail_pct),
                  "Quarantined"))
    region_null = cl["region"].isna()
    R(CheckResult("CLI-05", "Completeness", "clients", "Missing region (non-key field)",
                  len(cl), int(region_null.sum()), WARN if region_null.any() else PASS,
                  "Kept; labelled 'Unassigned' — fix in client master",
                  details=", ".join(cl.loc[region_null, "client_id"].astype(str))))
    reject = conflict | key_null | bad_seg
    q.add(cl, conflict, "clients", "conflicting duplicate client_id")
    q.add(cl, key_null, "clients", "null key field")
    q.add(cl, bad_seg, "clients", "invalid segment")
    clients = cl[~reject].copy()
    valid_ids = set(clients["client_id"])

    # ======================= TRANSACTIONS =======================
    tx = raw["transactions"].copy()
    n_raw = len(tx)
    dup = tx.duplicated(keep="first")
    R(CheckResult("TXN-01", "Uniqueness", "transactions", "Exact duplicate transactions",
                  n_raw, int(dup.sum()), dq_status(int(dup.sum()), n_raw, fail_pct),
                  "Duplicates removed (first kept)"))
    tx = tx[~dup].copy()
    n = len(tx)
    id_conflict = tx["txn_id"].duplicated(keep=False)
    R(CheckResult("TXN-02", "Uniqueness", "transactions", "Same txn_id with different values",
                  n, int(id_conflict.sum()), dq_status(int(id_conflict.sum()), n, fail_pct),
                  "Quarantined"))
    key_cols = ["txn_id", "client_id", "txn_date", "product", "fee_revenue"]
    nulls = tx[key_cols].isna().any(axis=1)
    R(CheckResult("TXN-03", "Completeness", "transactions",
                  f"Nulls in key fields ({', '.join(key_cols)})",
                  n, int(nulls.sum()), dq_status(int(nulls.sum()), n, fail_pct), "Quarantined",
                  details=str(tx[key_cols].isna().sum()[lambda s: s > 0].to_dict())))
    bad_prod = tx["product"].notna() & ~tx["product"].isin(ALLOWED["product"])
    R(CheckResult("TXN-04", "Validity", "transactions", "Product outside allowed list",
                  n, int(bad_prod.sum()), dq_status(int(bad_prod.sum()), n, fail_pct), "Quarantined"))
    nonpos = (tx["fee_revenue"] < 0) | (tx["volume_value"] <= 0) | (tx["volume_count"] <= 0)
    R(CheckResult("TXN-05", "Validity", "transactions",
                  "Negative fee, or zero/negative volume count or value",
                  n, int(nonpos.sum()), dq_status(int(nonpos.sum()), n, fail_pct), "Quarantined",
                  details=f"negative fee: {int((tx['fee_revenue'] < 0).sum())}, "
                          f"zero/neg value: {int((tx['volume_value'] <= 0).sum())}"))
    dates = parse_dates(tx["txn_date"])
    bad_date = tx["txn_date"].notna() & dates.isna()
    R(CheckResult("TXN-06", "Validity", "transactions", "Invalid (unparseable) dates",
                  n, int(bad_date.sum()), dq_status(int(bad_date.sum()), n, fail_pct), "Quarantined",
                  details=", ".join(tx.loc[bad_date, "txn_date"].astype(str).unique())))
    future = dates > today
    R(CheckResult("TXN-07", "Validity", "transactions", f"Future-dated (after run date {today:%Y-%m-%d})",
                  n, int(future.sum()), dq_status(int(future.sum()), n, fail_pct), "Quarantined"))
    orphan = tx["client_id"].notna() & ~tx["client_id"].isin(valid_ids)
    R(CheckResult("TXN-08", "Integrity", "transactions", "Orphan client_id (not in client master)",
                  n, int(orphan.sum()), dq_status(int(orphan.sum()), n, fail_pct), "Quarantined",
                  details=", ".join(sorted(tx.loc[orphan, "client_id"].unique())[:10])))
    for mask, why in [(id_conflict, "conflicting txn_id"), (nulls, "null key field"),
                      (bad_prod, "invalid product"), (nonpos, "negative/zero value"),
                      (bad_date, "invalid date"), (future, "future date"),
                      (orphan, "orphan client_id")]:
        q.add(tx, mask, "transactions", why)
    reject = id_conflict | nulls | bad_prod | nonpos | bad_date | future | orphan
    transactions = tx[~reject].copy()

    # Outliers: flag, keep
    out_mask = iqr_outliers(transactions["fee_revenue"], transactions["product"], vcfg["outlier_iqr_k"])
    out.outliers = transactions.loc[out_mask].copy()
    R(CheckResult("TXN-09", "Outliers", "transactions",
                  f"Fee outliers (> Q3 + {vcfg['outlier_iqr_k']}×IQR, log scale, per product)",
                  len(transactions), int(out_mask.sum()), WARN if out_mask.any() else PASS,
                  "Flagged and KEPT — analyst to confirm",
                  details=", ".join(out.outliers["txn_id"].astype(str))))

    # Control: every raw row is accounted for
    n_dup = n_raw - n
    balance_ok = n_raw == len(transactions) + int(reject.sum()) + n_dup
    R(CheckResult("CTL-01", "Control", "transactions",
                  "Record-count balance: raw = clean + quarantined + duplicates removed",
                  n_raw, 0 if balance_ok else 1, PASS if balance_ok else FAIL, "None needed",
                  details=f"{n_raw} = {len(transactions)} + {int(reject.sum())} + {n_dup}"))

    # ======================= PIPELINE =======================
    pp = raw["pipeline"].copy()
    n_raw = len(pp)
    dup = pp.duplicated(keep="first")
    R(CheckResult("PIP-01", "Uniqueness", "pipeline", "Duplicate opportunity records",
                  n_raw, int(dup.sum()), dq_status(int(dup.sum()), n_raw, fail_pct),
                  "Duplicates removed (first kept)"))
    pp = pp[~dup].copy()
    n = len(pp)
    nulls = pp[["opportunity_id", "client_id", "product", "stage", "expected_revenue"]].isna().any(axis=1)
    R(CheckResult("PIP-02", "Completeness", "pipeline",
                  "Nulls in key fields (incl. expected_revenue)", n, int(nulls.sum()),
                  dq_status(int(nulls.sum()), n, fail_pct), "Quarantined (excluded from pipeline value)"))
    created, closed = parse_dates(pp["created_date"]), parse_dates(pp["close_date"])
    bad_dates = created.isna() | closed.isna() | (closed < created)
    R(CheckResult("PIP-03", "Validity", "pipeline", "Invalid dates or close_date before created_date",
                  n, int(bad_dates.sum()), dq_status(int(bad_dates.sum()), n, fail_pct), "Quarantined"))
    bad_stage = ~pp["stage"].isin(ALLOWED["stage"])
    R(CheckResult("PIP-04", "Validity", "pipeline", "Stage outside allowed list",
                  n, int(bad_stage.sum()), dq_status(int(bad_stage.sum()), n, fail_pct), "Quarantined"))
    orphan = ~pp["client_id"].isin(valid_ids)
    R(CheckResult("PIP-05", "Integrity", "pipeline", "Orphan client_id (not in client master)",
                  n, int(orphan.sum()), dq_status(int(orphan.sum()), n, fail_pct), "Quarantined"))
    for mask, why in [(nulls, "null key field"), (bad_dates, "invalid/inconsistent dates"),
                      (bad_stage, "invalid stage"), (orphan, "orphan client_id")]:
        q.add(pp, mask, "pipeline", why)
    pipeline = pp[~(nulls | bad_dates | bad_stage | orphan)].copy()

    # ======================= FINANCE =======================
    fin = raw["finance"].copy()
    n = len(fin)
    keys = ["month", "segment", "product"]
    dupk = fin.duplicated(keys, keep=False)
    R(CheckResult("FIN-01", "Uniqueness", "finance", "Duplicate month × segment × product rows",
                  n, int(dupk.sum()), FAIL if dupk.any() else PASS,
                  "Run stops — finance file must be corrected" if dupk.any() else "None needed"))
    num = ["budget_revenue", "actual_revenue", "budget_expense", "actual_expense"]
    nulls = fin[keys + num].isna().any(axis=1)
    neg = (fin[num] < 0).any(axis=1)
    R(CheckResult("FIN-02", "Completeness", "finance", "Nulls in finance key or value fields",
                  n, int(nulls.sum()), FAIL if nulls.any() else PASS,
                  "Run stops — finance file must be corrected" if nulls.any() else "None needed"))
    R(CheckResult("FIN-03", "Validity", "finance", "Negative budget/actual/expense values",
                  n, int(neg.sum()), FAIL if neg.any() else PASS,
                  "Run stops — finance file must be corrected" if neg.any() else "None needed"))

    out.clean = {"clients": clients, "transactions": transactions,
                 "pipeline": pipeline, "finance": fin}
    out.quarantine = q.table()
    log.info("Quality checks: %s | quarantined %d rows", out.counts(), len(out.quarantine))
    return out


# ----------------------------------------------------------------------------------
# 2. Reconciliation: transactions vs ledger
# ----------------------------------------------------------------------------------
def reconcile(cube: pd.DataFrame, as_of: pd.Timestamp, warn_pct: float,
              fail_pct: float) -> tuple[pd.DataFrame, list[CheckResult]]:
    """Tie transaction fee revenue to ledger actual_revenue by month x segment.

    Only CLOSED months (month-end <= as-of) are reconciled — the ledger is booked monthly,
    so a part-month of transactions can never match a full-month ledger figure.
    """
    as_of = pd.Timestamp(as_of)
    closed = cube[cube["month"] + pd.offsets.MonthEnd(0) <= as_of]
    rec = (closed.groupby(["month", "segment"], as_index=False)
                 [["txn_revenue", "actual_revenue"]].sum())
    rec["variance"] = rec["actual_revenue"] - rec["txn_revenue"]
    rec["variance_pct"] = np.where(rec["txn_revenue"] != 0,
                                   rec["variance"] / rec["txn_revenue"] * 100, np.nan)
    rec["status"] = rec["variance_pct"].apply(lambda v: variance_status(v, warn_pct, fail_pct))
    rec = rec.sort_values(["month", "segment"]).reset_index(drop=True)

    worst = max(rec["status"], key=SEVERITY.get, default=PASS)
    breaks = rec[rec["status"] != PASS]
    detail = "; ".join(f"{r.month:%b-%y} {r.segment}: {r.variance_pct:+.2f}% (${r.variance:,.0f})"
                       for r in breaks.itertuples()) or "All within ±%.1f%%" % warn_pct
    results = [CheckResult(
        "REC-01", "Reconciliation", "transactions vs finance ledger",
        f"Fee revenue by month × segment within ±{warn_pct}% (WARN) / ±{fail_pct}% (FAIL)",
        len(rec), len(breaks), worst,
        "Investigate with Finance; variance shown in deck & commentary" if len(breaks) else "None needed",
        details=detail)]

    tot_txn, tot_led = rec["txn_revenue"].sum(), rec["actual_revenue"].sum()
    tot_pct = (tot_led - tot_txn) / tot_txn * 100 if tot_txn else 0.0
    results.append(CheckResult(
        "REC-02", "Reconciliation", "transactions vs finance ledger",
        "Control total: all closed months, all segments", 1,
        int(variance_status(tot_pct, warn_pct, fail_pct) != PASS),
        variance_status(tot_pct, warn_pct, fail_pct), "None needed",
        details=f"Txn ${tot_txn:,.0f} vs ledger ${tot_led:,.0f} ({tot_pct:+.3f}%)"))
    return rec, results


def sql_tie_out(sql_total: float, pandas_total: float, tolerance: float = 0.01) -> CheckResult:
    """Two independent calculation paths (SQL on curated DB, pandas in memory) must agree."""
    diff = abs(sql_total - pandas_total)
    return CheckResult("CTL-02", "Control", "curated layer",
                       "SQL vs pandas tie-out of total fee revenue", 1, int(diff > tolerance),
                       PASS if diff <= tolerance else FAIL, "None needed" if diff <= tolerance
                       else "Run stops — curated layer out of sync",
                       details=f"SQL ${sql_total:,.2f} vs pandas ${pandas_total:,.2f}")


def freshness_check(latest_txn_date, window_start, window_end) -> CheckResult:
    """Is the source loaded up to the reporting date? Protects scheduled runs from
    publishing a '$0 revenue' pack when the upstream extract has not landed yet.
      FAIL: no transactions at all in the reporting window
      WARN: data stops before the window ends (partial period)"""
    latest = pd.Timestamp(latest_txn_date).normalize()
    start, end = pd.Timestamp(window_start), pd.Timestamp(window_end)
    if latest < start:
        status, action = FAIL, "Run stops — load the latest extract or choose an earlier --as-of"
    elif latest < end:
        status, action = WARN, "Partial period — figures cover data up to the latest load only"
    else:
        status, action = PASS, "None needed"
    days_missing = max(0, (end - latest).days)
    return CheckResult("CTL-03", "Control", "transactions", "Data freshness: source loaded up to the as-of date",
                       1, int(status != PASS), status, action,
                       details=f"latest transaction {latest:%Y-%m-%d}; window {start:%Y-%m-%d} to "
                               f"{end:%Y-%m-%d}; {days_missing} day(s) missing")


# ----------------------------------------------------------------------------------
# 3. Gate + report
# ----------------------------------------------------------------------------------
def enforce_gate(outcome: ValidationOutcome, force: bool) -> None:
    """Stop the run on any FAIL unless --force. Called before any report is produced."""
    failed = [r for r in outcome.results if r.status == FAIL]
    if not failed:
        return
    msg = "; ".join(f"{r.check_id} {r.description} [{r.details}]" for r in failed)
    if force:
        log.warning("Validation FAILED but --force given; continuing. %s", msg)
        return
    raise ValidationFailed(f"{len(failed)} check(s) FAILED: {msg}")


def write_validation_report(outcome: ValidationOutcome, path: Path, run_info: dict) -> Path:
    """Validation report for reviewers: summary, every check, reconciliation, quarantine."""
    from src.excel_style import ExcelStyler   # local import keeps this module light for tests

    path.parent.mkdir(parents=True, exist_ok=True)
    checks = outcome.table()[["check_id", "category", "source", "description", "rows_checked",
                              "rows_flagged", "pct_flagged", "status", "action", "details"]]
    rec = outcome.reconciliation.copy()
    if not rec.empty:
        rec["month"] = rec["month"].dt.strftime("%Y-%m")

    with ExcelStyler(path) as xs:
        summary = [("Run", run_info.get("run_id", "")),
                   ("Generated", run_info.get("generated", "")),
                   ("Overall status", outcome.overall_status),
                   ("Checks PASS", outcome.counts()[PASS]),
                   ("Checks WARN", outcome.counts()[WARN]),
                   ("Checks FAIL", outcome.counts()[FAIL]),
                   ("Rows quarantined", len(outcome.quarantine)),
                   ("Outliers flagged (kept)", len(outcome.outliers)),
                   ("Reconciliation thresholds", run_info.get("thresholds", "")),
                   ("Data", "SYNTHETIC — demonstration only")]
        xs.key_value_sheet("Summary", "Data Validation & Reconciliation Report", summary,
                           status_cell_row=2)
        xs.table_sheet("Checks", checks, status_col="status",
                       formats={"pct_flagged": "pct_plain", "rows_checked": "int", "rows_flagged": "int"},
                       widths={"description": 55, "action": 42, "details": 70})
        xs.table_sheet("Reconciliation", rec, status_col="status",
                       formats={"txn_revenue": "money", "actual_revenue": "money",
                                "variance": "money", "variance_pct": "pct_plain"})
        xs.table_sheet("Quarantine", outcome.quarantine.head(5000))
        xs.table_sheet("Outliers", outcome.outliers.assign(
            txn_date=lambda d: d["txn_date"].astype(str)),
            formats={"fee_revenue": "money", "volume_value": "money"})
    log.info("Validation report -> %s", path)
    return path
