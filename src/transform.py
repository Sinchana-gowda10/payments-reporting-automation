"""
transform.py — the "T" in ETL. Merges the three (already cleaned) sources into one
reporting model that every KPI, chart and report reads from.

Input : the CLEAN tables returned by validation.run_quality_checks()
Output: a dict ("the reporting model"):
    txn       transactions enriched with client attributes (segment, region, ...)
    clients   de-duplicated client master
    pipeline  opportunities enriched with client segment/region
    finance   budget + ledger actuals + expenses (month x segment x product)
    cube      monthly transaction revenue joined to finance on month x segment x product
              -> one table for vs-budget, reconciliation and expense metrics

It also publishes the curated tables (fact_payments, dim_clients) back to the database so
the analytical SQL in /sql runs on validated data only (raw -> curated -> marts).
"""
from __future__ import annotations

import logging

import pandas as pd
from sqlalchemy.engine import Engine

log = logging.getLogger(__name__)

CLIENT_ATTRS = ["client_id", "client_name", "segment", "region", "industry",
                "relationship_manager", "onboard_date"]


def build_reporting_model(clean: dict[str, pd.DataFrame]) -> dict[str, pd.DataFrame]:
    clients = clean["clients"].copy()
    clients["region"] = clients["region"].fillna("Unassigned")   # keep the client, label the gap
    clients["onboard_date"] = pd.to_datetime(clients["onboard_date"])

    # ---- transactions + client attributes (many-to-one join, validated below)
    txn = clean["transactions"].merge(clients[CLIENT_ATTRS], on="client_id", how="inner",
                                      validate="many_to_one")
    txn["txn_date"] = pd.to_datetime(txn["txn_date"])
    txn["month"] = txn["txn_date"].dt.to_period("M").dt.to_timestamp()

    # ---- pipeline + client attributes
    pipe = clean["pipeline"].merge(clients[["client_id", "client_name", "segment", "region"]],
                                   on="client_id", how="left", validate="many_to_one")
    pipe["created_date"] = pd.to_datetime(pipe["created_date"])
    pipe["close_date"] = pd.to_datetime(pipe["close_date"])

    # ---- finance
    fin = clean["finance"].copy()
    fin["month"] = pd.to_datetime(fin["month"])

    # ---- the cube: transaction revenue by month x segment x product, next to finance
    txn_monthly = (txn.groupby(["month", "segment", "product"], as_index=False)
                      .agg(txn_revenue=("fee_revenue", "sum"),
                           volume_count=("volume_count", "sum"),
                           volume_value=("volume_value", "sum")))
    cube = fin.merge(txn_monthly, on=["month", "segment", "product"], how="outer")
    num_cols = ["budget_revenue", "actual_revenue", "budget_expense", "actual_expense",
                "txn_revenue", "volume_count", "volume_value"]
    cube[num_cols] = cube[num_cols].fillna(0.0)

    model = {"txn": txn, "clients": clients, "pipeline": pipe, "finance": fin, "cube": cube}
    log.info("Reporting model: %d txns, %d clients, %d opportunities, %d cube rows",
             len(txn), len(clients), len(pipe), len(cube))
    return model


def publish_curated(engine: Engine, model: dict[str, pd.DataFrame]) -> None:
    """Write the validated layer back to the database for the analytical SQL."""
    fact = model["txn"][["txn_id", "client_id", "product", "txn_date", "volume_count",
                         "volume_value", "fee_revenue"]].copy()
    fact["txn_date"] = fact["txn_date"].dt.strftime("%Y-%m-%d")
    dim = model["clients"][CLIENT_ATTRS].copy()
    dim["onboard_date"] = dim["onboard_date"].dt.strftime("%Y-%m-%d")
    with engine.begin() as conn:            # one transaction: both tables or neither
        fact.to_sql("fact_payments", conn, if_exists="replace", index=False, chunksize=10_000)
        dim.to_sql("dim_clients", conn, if_exists="replace", index=False)
    log.info("Published curated layer: fact_payments (%d), dim_clients (%d)", len(fact), len(dim))
