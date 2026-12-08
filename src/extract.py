"""
extract.py — the "E" in ETL. Pulls data from the three source systems into pandas.

    Source 1  database (SQLite/MySQL)  -> clients, transactions   via /sql/*.sql files
    Source 2  sales_pipeline.csv       -> CRM opportunities
    Source 3  finance_budget.xlsx      -> budget, ledger actuals, expenses

Why keep SQL in .sql files rather than Python strings?
  - analysts and reviewers can read/test the queries on their own,
  - git shows clean diffs when a query changes,
  - the same file runs on SQLite and MySQL.
"""
from __future__ import annotations

import logging
import re
from pathlib import Path

import pandas as pd
from sqlalchemy import text
from sqlalchemy.engine import Engine

from src.config import PROJECT_ROOT, load_config, path_from_config

log = logging.getLogger(__name__)


def read_sql_file(name: str, sql_dir: Path | None = None) -> str:
    """Load sql/<name>.sql as a string."""
    sql_dir = sql_dir or PROJECT_ROOT / load_config()["paths"]["sql_dir"]
    return (sql_dir / f"{name}.sql").read_text(encoding="utf-8")


def run_sql(engine: Engine, name: str, **params) -> pd.DataFrame:
    """Run a .sql file with named parameters (e.g. :start, :end) and return a DataFrame.
    Parameters are passed as bind variables — never pasted into the SQL string — which
    prevents SQL injection and lets the database cache the query plan."""
    # Strip '-- comments' first: SQLAlchemy would otherwise read ':end' inside a comment
    # as a bind parameter. (Our SQL never puts '--' inside string literals.)
    sql = re.sub(r"--[^\n]*", "", read_sql_file(name))
    with engine.connect() as conn:
        df = pd.read_sql(text(sql), conn, params=params)
    log.debug("SQL %-36s -> %6d rows", name, len(df))
    return df


def extract_raw(cfg: dict, engine: Engine) -> dict[str, pd.DataFrame]:
    """Read all three sources RAW (no cleaning) and return them in a dict."""
    clients = run_sql(engine, "raw_clients")
    transactions = run_sql(engine, "raw_transactions")

    # dtype=str for IDs/dates: we validate the text ourselves rather than letting pandas
    # silently guess (a bad date like 2026-02-30 must reach validation, not crash here).
    pipeline = pd.read_csv(path_from_config(cfg, "pipeline_csv"),
                           dtype={"opportunity_id": str, "client_id": str,
                                  "created_date": str, "close_date": str})
    finance = pd.read_excel(path_from_config(cfg, "finance_xlsx"), sheet_name="budget_vs_actual")
    finance["month"] = pd.to_datetime(finance["month"]).dt.strftime("%Y-%m-%d")

    raw = {"clients": clients, "transactions": transactions,
           "pipeline": pipeline, "finance": finance}
    for k, v in raw.items():
        log.info("Extracted %-12s %7d rows", k, len(v))
    return raw
