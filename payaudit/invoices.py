"""Invoice lines: the audited unit.

Every raw transaction batch in the payments database is billed as one invoice line.
The billed amount is the transaction fee; the EXPECTED amount comes from the contracted
rate card (count x per-item rate + value x basis points).  On top of the data-quality
issues already in the v1 sources, a small, exactly-counted set of invoice-only defects is
added with its own seed (missing reference, wrong currency, off-contract rate, duplicate
invoice) so every rule has something real to find.
"""
from __future__ import annotations

import logging
from pathlib import Path

import numpy as np
import pandas as pd

log = logging.getLogger(__name__)

INVOICE_COLUMNS = ["line_id", "invoice_id", "source_txn_id", "vendor", "contract_id", "client_id",
                   "product", "service_date", "volume_count", "volume_value", "currency",
                   "applied_item_rate", "applied_bps", "billed_amount", "reference"]
NUMERIC = ["volume_count", "volume_value", "applied_item_rate", "applied_bps", "billed_amount"]


class SourceSchemaError(ValueError):
    """The invoice file is missing, empty, truncated or does not have the expected columns."""


def rate_frame(acfg: dict) -> pd.DataFrame:
    rates = acfg["contract"]["rates"]
    return pd.DataFrame([{"product": p, **r} for p, r in rates.items()])


def expected_amount(df: pd.DataFrame, acfg: dict) -> pd.Series:
    """Contract-expected amount per line (NaN when the product has no contract)."""
    r = rate_frame(acfg).set_index("product")
    per_item = df["product"].map(r["per_item"])
    bps = df["product"].map(r["bps"])
    return (df["volume_count"] * per_item + df["volume_value"] * bps / 10_000).round(2)


def build_invoice_lines(transactions: pd.DataFrame, acfg: dict,
                        client_ids: set[str] | None = None) -> tuple[pd.DataFrame, dict]:
    """Turn RAW transactions into invoice lines and inject the invoice-only defects.
    client_ids: the client master; defects are only injected on lines of known clients."""
    gen = acfg["invoice_generation"]
    rng = np.random.default_rng(gen["seed"])
    rates = rate_frame(acfg).set_index("product")
    tx = transactions.reset_index(drop=True)

    month = tx["txn_date"].fillna("").astype(str).str[:7].str.replace("-", "", regex=False)
    client = tx["client_id"].fillna("UNKNOWN").astype(str)
    lines = pd.DataFrame({
        "line_id": [f"L{i:07d}" for i in range(1, len(tx) + 1)],
        "invoice_id": "INV-" + month.where(month != "", "000000") + "-" + client,
        "source_txn_id": tx["txn_id"],
        "vendor": tx["product"].map(rates["vendor"]),
        "contract_id": tx["product"].map(rates["contract_id"]),
        "client_id": tx["client_id"],
        "product": tx["product"],
        "service_date": tx["txn_date"],
        "volume_count": tx["volume_count"],
        "volume_value": tx["volume_value"],
        "currency": acfg["contract"]["currency"],
        "applied_item_rate": tx["product"].map(rates["per_item"]),
        "applied_bps": tx["product"].map(rates["bps"]),
        "billed_amount": tx["fee_revenue"],
        "reference": "PO-" + client + "-" + tx["product"].fillna("NA").astype(str).str[:3].str.upper(),
    })

    # Only otherwise-clean lines receive an injected defect, so each defect is counted once.
    exp = expected_amount(lines, acfg)
    dates = pd.to_datetime(lines["service_date"], format="%Y-%m-%d", errors="coerce")
    clean = (lines["billed_amount"].gt(0) & lines["volume_value"].gt(0) & lines["volume_count"].gt(0)
             & lines["client_id"].isin(client_ids or set()) & lines["product"].isin(rates.index)
             & dates.notna() & (dates <= pd.Timestamp("2026-11-30"))
             & ~lines["source_txn_id"].duplicated(keep=False) & (lines["billed_amount"] - exp).abs().le(0.05))
    n_each = [gen["missing_reference"], gen["currency_mismatch"], gen["rate_outside_contract"],
              gen["duplicate_invoices"]]
    candidates = np.flatnonzero(clean.to_numpy())
    if len(candidates) < sum(n_each):
        raise ValueError(f"only {len(candidates)} clean lines to inject {sum(n_each)} invoice defects into")
    picks = rng.choice(candidates, sum(n_each), replace=False)
    miss, cur, rate, dup = np.split(picks, np.cumsum(n_each)[:-1])

    lines.loc[miss, "reference"] = None
    lines.loc[cur, "currency"] = gen["wrong_currency"]
    up = gen["rate_uplift"]
    item_priced = lines.loc[rate, "applied_item_rate"] > 0
    lines.loc[rate, "applied_item_rate"] = np.where(item_priced, lines.loc[rate, "applied_item_rate"] * up,
                                                    lines.loc[rate, "applied_item_rate"])
    lines.loc[rate, "applied_bps"] = np.where(item_priced, lines.loc[rate, "applied_bps"],
                                              lines.loc[rate, "applied_bps"] * up)
    lines.loc[rate, "billed_amount"] = (lines.loc[rate, "volume_count"] * lines.loc[rate, "applied_item_rate"]
                                        + lines.loc[rate, "volume_value"] * lines.loc[rate, "applied_bps"]
                                        / 10_000).round(2)
    copies = lines.loc[dup].copy()
    copies["line_id"] = [f"L{i:07d}" for i in range(len(lines) + 1, len(lines) + 1 + len(copies))]
    lines = pd.concat([lines, copies], ignore_index=True)

    injected = {"missing_reference": len(miss), "currency_mismatch": len(cur),
                "rate_outside_contract": len(rate), "duplicate_invoices": len(dup),
                "rate_line_ids": lines.loc[rate, "line_id"].tolist()}
    return lines[INVOICE_COLUMNS], injected


def write_invoice_lines(transactions: pd.DataFrame, acfg: dict, path: Path, client_ids: set[str]) -> dict:
    lines, injected = build_invoice_lines(transactions, acfg, client_ids)
    path.parent.mkdir(parents=True, exist_ok=True)
    lines.to_csv(path, index=False)
    log.info("Wrote %d invoice lines -> %s (injected: %s)", len(lines), path,
             {k: v for k, v in injected.items() if k != "rate_line_ids"})
    return {"lines": len(lines), **injected}


def load_invoice_lines(path: Path) -> pd.DataFrame:
    """Read the invoice file and fail loudly (SourceSchemaError) if it is unusable."""
    if not path.exists():
        raise FileNotFoundError(f"invoice source not found: {path}")
    try:
        df = pd.read_csv(path, dtype={"line_id": str, "invoice_id": str, "source_txn_id": str,
                                      "client_id": str, "service_date": str, "reference": str})
    except (pd.errors.EmptyDataError, pd.errors.ParserError, UnicodeDecodeError) as exc:
        raise SourceSchemaError(f"invoice source unreadable: {path}: {exc}") from exc
    missing = [c for c in INVOICE_COLUMNS if c not in df.columns]
    if missing:
        raise SourceSchemaError(f"invoice source {path.name} missing column(s): {', '.join(missing)}")
    if df.empty:
        raise SourceSchemaError(f"invoice source {path.name} has no rows")
    for c in NUMERIC:
        bad = pd.to_numeric(df[c], errors="coerce").isna() & df[c].notna()
        if bad.any():
            raise SourceSchemaError(f"invoice source {path.name}: {int(bad.sum())} non-numeric value(s) in {c}")
        df[c] = pd.to_numeric(df[c], errors="coerce")
    return df[INVOICE_COLUMNS]
