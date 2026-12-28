"""Shared pytest fixtures: tiny, hand-built datasets whose correct answers we know.
Tests never depend on the random generated data, so they are fast and deterministic."""
from datetime import date

import numpy as np
import pandas as pd
import pytest

from src.config import load_config


@pytest.fixture()
def cfg():
    return load_config()


@pytest.fixture()
def today():
    return date(2026, 12, 8)


@pytest.fixture()
def raw_sources():
    clients = pd.DataFrame({
        "client_id": ["C1", "C2", "C3"],
        "client_name": ["Alpha Co", "Beta LLC", "Gamma Inc."],
        "segment": ["Corporate", "Middle Market", "Business Banking"],
        "region": ["North", None, "West"],
        "industry": ["Retail"] * 3,
        "onboard_date": ["2020-01-01", "2024-05-01", "2026-11-03"],
        "relationship_manager": ["RM A"] * 3,
    })
    # 30 normal ACH rows with fees 90..119 (so the outlier test has a distribution)
    rng = np.random.default_rng(0)
    n = 30
    tx = pd.DataFrame({
        "txn_id": [f"T{i:03d}" for i in range(n)],
        "client_id": rng.choice(["C1", "C2", "C3"], n),
        "txn_date": [f"2026-11-{(i % 28) + 1:02d}" for i in range(n)],
        "product": ["ACH"] * n,
        "volume_count": [10] * n,
        "volume_value": [1000.0] * n,
        "fee_revenue": [90.0 + i for i in range(n)],
    })
    bad = pd.DataFrame([
        # txn_id, client, date, product, count, value, fee
        ["T900", None, "2026-11-05", "ACH", 1, 10.0, 5.0],            # null client
        ["T901", "C1", "2026-11-05", "ACH", 1, 10.0, -50.0],          # negative fee
        ["T902", "C1", "2026-11-05", "ACH", 1, 0.0, 5.0],             # zero value
        ["T903", "C1", "2026-02-30", "ACH", 1, 10.0, 5.0],            # impossible date
        ["T904", "C1", "2027-03-01", "ACH", 1, 10.0, 5.0],            # future date
        ["T905", "C999", "2026-11-05", "ACH", 1, 10.0, 5.0],          # orphan client
        ["T906", "C2", "2026-11-06", "ACH", 10, 1000.0, 250_000.0],   # outlier (kept)
    ], columns=tx.columns)
    transactions = pd.concat([tx, bad, tx.iloc[[0, 1]]], ignore_index=True)  # + 2 exact dups

    pipeline = pd.DataFrame({
        "opportunity_id": ["O1", "O2", "O3", "O3"],                   # O3 duplicated
        "client_id": ["C1", "C2", "C3", "C3"],
        "product": ["ACH", "Wires", "ACH", "ACH"],
        "stage": ["Won", "Lost", "Proposal", "Proposal"],
        "expected_revenue": [100.0, np.nan, 300.0, 300.0],            # O2 null value
        "created_date": ["2026-01-01", "2026-02-01", "2026-10-01", "2026-10-01"],
        "close_date": ["2026-03-01", "2026-04-01", "2027-01-01", "2027-01-01"],
        "sales_owner": ["S"] * 4,
    })
    finance = pd.DataFrame({
        "month": ["2026-11-01"] * 2, "segment": ["Corporate", "Middle Market"],
        "product": ["ACH", "ACH"], "budget_revenue": [1000.0, 1000.0],
        "actual_revenue": [1000.0, 1000.0], "budget_expense": [500.0, 500.0],
        "actual_expense": [480.0, 520.0],
    })
    return {"clients": clients, "transactions": transactions,
            "pipeline": pipeline, "finance": finance}


def make_cube(rows):
    """rows: list of (month, segment, txn_revenue, ledger_actual) -> reconciliation cube."""
    return pd.DataFrame([{"month": pd.Timestamp(m), "segment": s, "product": "ACH",
                          "txn_revenue": t, "actual_revenue": a} for m, s, t, a in rows])


@pytest.fixture()
def tiny_model():
    clients = pd.DataFrame({"client_id": ["A", "B"], "client_name": ["A Co", "B Co"],
                            "segment": ["Corporate", "Middle Market"], "region": ["North", "South"],
                            "onboard_date": pd.to_datetime(["2020-01-01", "2026-11-10"])})
    rows = [  # date, client, product, fee
        ("2025-11-15", "A", "ACH", 1000.0),                       # last year
        ("2026-10-15", "A", "ACH", 1100.0),                       # prior month
        ("2026-11-05", "A", "ACH", 1050.0),                       # current month
        ("2026-11-12", "B", "Real-Time Payments", 450.0),         # current month
    ]
    txn = pd.DataFrame(rows, columns=["txn_date", "client_id", "product", "fee_revenue"])
    txn["txn_date"] = pd.to_datetime(txn["txn_date"])
    txn = txn.merge(clients, on="client_id")
    txn["volume_count"], txn["volume_value"] = 10, 1000.0
    cube = pd.DataFrame({
        "month": pd.to_datetime(["2026-11-01", "2026-11-01", "2026-10-01", "2025-11-01"]),
        "segment": ["Corporate", "Middle Market", "Corporate", "Corporate"],
        "product": ["ACH", "Real-Time Payments", "ACH", "ACH"],
        "budget_revenue": [1200.0, 300.0, 1000.0, 900.0],
        "budget_expense": [600.0, 150.0, 500.0, 450.0],
        "actual_expense": [700.0, 200.0, 550.0, 500.0],
        "txn_revenue": [1050.0, 450.0, 1100.0, 1000.0],
        "actual_revenue": [1050.0, 450.0, 1100.0, 1000.0],
        "volume_count": 0, "volume_value": 0.0})
    pipeline = pd.DataFrame({
        "opportunity_id": ["O1", "O2", "O3", "O4"], "client_id": ["A", "A", "B", "B"],
        "product": ["ACH", "Wires", "Real-Time Payments", "ACH"],
        "stage": ["Won", "Lost", "Won", "Proposal"],
        "expected_revenue": [100_000.0, 50_000.0, 200_000.0, 400_000.0],
        "created_date": pd.to_datetime(["2026-08-01"] * 4),
        "close_date": pd.to_datetime(["2026-11-03", "2026-11-20", "2026-11-25", "2027-02-01"])})
    return {"txn": txn, "clients": clients, "cube": cube, "pipeline": pipeline}



# ----------------------------------------------------------------------------------
# v2 invoice-audit fixtures
# ----------------------------------------------------------------------------------
import copy  # noqa: E402

from payaudit.config import AuditPaths, load_audit_config  # noqa: E402


@pytest.fixture()
def acfg():
    """Audit config with small injection counts (the tiny fixtures have few clean lines)."""
    a = copy.deepcopy(load_audit_config())
    a["invoice_generation"].update(missing_reference=2, currency_mismatch=2, rate_outside_contract=2,
                                   duplicate_invoices=2)
    return a


@pytest.fixture()
def audit_paths_tmp(tmp_path):
    return AuditPaths(invoice_csv=tmp_path / "invoice_lines.csv", output_dir=tmp_path / "audit",
                      log_dir=tmp_path / "logs")


@pytest.fixture()
def contract_raw(raw_sources):
    """raw_sources with fees priced exactly on the ACH contract (count x 0.25 + value x 0.2 bps),
    so only the deliberately bad rows fail the audit."""
    raw = copy.deepcopy(raw_sources)
    tx = raw["transactions"]
    normal = tx["txn_id"].str.match(r"^T0\d\d$")
    tx.loc[normal, "volume_value"] = 100_000.0 + tx.loc[normal].index * 1000
    tx.loc[normal, "fee_revenue"] = (tx.loc[normal, "volume_count"] * 0.25
                                     + tx.loc[normal, "volume_value"] * 0.2 / 10_000).round(2)
    # keep the 2 exact duplicates exact copies of their (re-priced) originals
    for dup_idx, orig in zip(tx.index[-2:], ["T000", "T001"]):
        tx.loc[dup_idx] = tx.loc[tx["txn_id"] == orig].iloc[0].to_numpy()
    raw["transactions"] = tx
    return raw


def make_line(**kw):
    """One clean ACH invoice line priced on contract; override any field."""
    base = {"line_id": "L1", "invoice_id": "INV-202611-C1", "source_txn_id": "T1", "vendor": "Processor ACH-01",
            "contract_id": "CT-ACH-2025", "client_id": "C1", "product": "ACH", "service_date": "2026-11-05",
            "volume_count": 100, "volume_value": 50_000.0, "currency": "USD", "applied_item_rate": 0.25,
            "applied_bps": 0.2, "billed_amount": 26.0, "reference": "PO-C1-ACH"}
    base.update(kw)
    return base
