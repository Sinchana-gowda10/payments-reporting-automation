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
