"""Rules engine: evaluates every invoice line against the rules in audit_rules.yaml.

Each `check` named in the YAML maps to an evaluator below that returns a boolean mask over
the invoice lines.  Reused rules do not re-implement v1 logic: they read the outcome of
src/validation.py (quarantine reasons, IQR outliers, reconciliation table), so the audit and
the reporting pack can never disagree about the same row.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from payaudit.config import SEVERITY_RANK
from payaudit.invoices import rate_frame


@dataclass
class AuditContext:
    """Inputs the evaluators share, computed once per run."""
    acfg: dict
    expected: pd.Series
    quarantine_reasons: dict[str, set[str]] = field(default_factory=dict)  # txn_id -> reasons
    outlier_txn_ids: set[str] = field(default_factory=set)
    reconciliation: pd.DataFrame = field(default_factory=pd.DataFrame)


@dataclass
class AuditResult:
    lines_audited: int
    findings: pd.DataFrame       # one row per dispute candidate (line or ledger break)
    hits: pd.DataFrame           # every (line_ref, rule_id) failure, incl. non-primary ones
    rule_stats: pd.DataFrame     # per rule: hits, disputes, value at risk


def _over_tolerance(diff: pd.Series, base: pd.Series, tol: dict) -> pd.Series:
    """diff exceeds BOTH the relative and the absolute tolerance."""
    return diff.gt(base.abs() * tol.get("pct", 0) / 100) & diff.gt(tol.get("abs", 0))


def _quarantined(lines, ctx, rule):
    wanted = set(rule["reasons"])
    ids = {t for t, reasons in ctx.quarantine_reasons.items() if reasons & wanted}
    return lines["source_txn_id"].isin(ids)


def _outlier(lines, ctx, rule):
    return lines["source_txn_id"].isin(ctx.outlier_txn_ids)


def _duplicate(lines, ctx, rule):
    key = ["invoice_id", "reference", "product", "service_date", "volume_count", "volume_value", "billed_amount"]
    return lines[key].astype(str).duplicated(keep="first")


def _overbilling(lines, ctx, rule):
    return _over_tolerance(lines["billed_amount"] - ctx.expected, ctx.expected, rule["tolerance"]).fillna(False)


def _underbilling(lines, ctx, rule):
    return _over_tolerance(ctx.expected - lines["billed_amount"], ctx.expected, rule["tolerance"]).fillna(False)


def _rate(lines, ctx, rule):
    r = rate_frame(ctx.acfg).set_index("product")
    pct = rule["tolerance"].get("pct", 0) / 100
    out = pd.Series(False, index=lines.index)
    for col, contract_col in [("applied_item_rate", "per_item"), ("applied_bps", "bps")]:
        contract = lines["product"].map(r[contract_col])
        diff = (lines[col] - contract).abs()
        out |= (diff > contract.abs() * pct + 1e-9).fillna(False) & contract.notna()
    return out


def _currency(lines, ctx, rule):
    return lines["currency"].notna() & lines["currency"].ne(ctx.acfg["contract"]["currency"])


def _missing_reference(lines, ctx, rule):
    return lines["reference"].isna() | lines["reference"].astype(str).str.strip().eq("")


EVALUATORS: dict[str, Callable] = {
    "reused_quarantine": _quarantined, "reused_outlier": _outlier, "duplicate_invoice": _duplicate,
    "overbilling": _overbilling, "underbilling": _underbilling, "rate_outside_contract": _rate,
    "currency_mismatch": _currency, "missing_reference": _missing_reference,
}
AGGREGATE_CHECKS = {"ledger_reconciliation"}


def _ledger_findings(ctx: AuditContext, rule: dict) -> pd.DataFrame:
    rec = ctx.reconciliation
    if rec.empty:
        return pd.DataFrame()
    breaks = rec[rec["variance_pct"].abs() > rule["tolerance"].get("pct", 0)]
    return pd.DataFrame({
        "line_ref": [f"REC-{m:%Y-%m}-{s}" for m, s in zip(breaks["month"], breaks["segment"])],
        "invoice_id": "", "vendor": "", "client_id": "", "product": "",
        "segment": breaks["segment"].to_numpy(),
        "service_date": [f"{m:%Y-%m}" for m in breaks["month"]],
        "billed": breaks["txn_revenue"].round(2).to_numpy(),
        "expected": breaks["actual_revenue"].round(2).to_numpy(),
        "rule_id": rule["id"],
    })


def evaluate(lines: pd.DataFrame, ctx: AuditContext) -> AuditResult:
    rules = ctx.acfg["rules"]
    order = {r["id"]: i for i, r in enumerate(rules)}
    by_id = {r["id"]: r for r in rules}
    hit_frames, aggregate = [], []
    for rule in rules:
        if rule["check"] in AGGREGATE_CHECKS:
            aggregate.append(_ledger_findings(ctx, rule))
            continue
        if rule["check"] not in EVALUATORS:
            raise KeyError(f"{rule['id']}: unknown check {rule['check']!r}")
        mask = EVALUATORS[rule["check"]](lines, ctx, rule)
        hit_frames.append(pd.DataFrame({"idx": np.flatnonzero(mask.to_numpy()), "rule_id": rule["id"]}))

    hits = pd.concat(hit_frames, ignore_index=True) if hit_frames else pd.DataFrame(columns=["idx", "rule_id"])
    hits["sev"] = hits["rule_id"].map(lambda r: SEVERITY_RANK[by_id[r]["severity"]])
    hits["ord"] = hits["rule_id"].map(order)
    hits = hits.sort_values(["idx", "sev", "ord"])
    primary = hits.drop_duplicates("idx", keep="first").set_index("idx")
    also = hits.groupby("idx")["rule_id"].agg(list)

    sel = lines.loc[primary.index]
    line_findings = pd.DataFrame({
        "line_ref": sel["line_id"].to_numpy(), "invoice_id": sel["invoice_id"].fillna("").to_numpy(),
        "vendor": sel["vendor"].fillna("").to_numpy(), "client_id": sel["client_id"].fillna("").to_numpy(),
        "product": sel["product"].fillna("").to_numpy(), "segment": "",
        "service_date": sel["service_date"].fillna("").astype(str).to_numpy(),
        "billed": sel["billed_amount"].to_numpy(), "expected": ctx.expected.loc[primary.index].to_numpy(),
        "rule_id": primary["rule_id"].to_numpy(),
    })
    line_findings["also_failed"] = [", ".join(r for r in also[i] if r != p)
                                    for i, p in zip(primary.index, primary["rule_id"])]
    findings = pd.concat([line_findings] + [a.assign(also_failed="") for a in aggregate if not a.empty],
                         ignore_index=True)

    findings["severity"] = findings["rule_id"].map(lambda r: by_id[r]["severity"])
    findings["rule_owner"] = findings["rule_id"].map(lambda r: by_id[r]["owner"])
    findings["rule_name"] = findings["rule_id"].map(lambda r: by_id[r].get("name", r))
    findings["variance"] = (findings["billed"] - findings["expected"]).round(2)
    basis = findings["rule_id"].map(lambda r: by_id[r]["value_basis"])
    var_abs = findings["variance"].abs()
    findings["value_at_risk"] = np.where(basis.eq("variance") & var_abs.notna(), var_abs,
                                         findings["billed"].abs()).round(2)
    findings["value_at_risk"] = findings["value_at_risk"].fillna(0.0)
    findings["dispute_key"] = findings["rule_id"] + "|" + findings["line_ref"]

    all_hits = pd.concat(
        [pd.DataFrame({"line_ref": lines["line_id"].to_numpy()[hits["idx"].to_numpy()],
                       "rule_id": hits["rule_id"].to_numpy()})]
        + [a[["line_ref", "rule_id"]] for a in aggregate if not a.empty], ignore_index=True)
    stats = pd.DataFrame([{
        "rule_id": r["id"], "name": r.get("name", r["id"]), "severity": r["severity"], "owner": r["owner"],
        "reuses": ", ".join(r.get("reuses", [])),
        "hits": int((all_hits["rule_id"] == r["id"]).sum()),
        "disputes": int((findings["rule_id"] == r["id"]).sum()),
        "value_at_risk": round(float(findings.loc[findings["rule_id"] == r["id"], "value_at_risk"].sum()), 2),
    } for r in rules])
    return AuditResult(len(lines), findings, all_hits, stats)
