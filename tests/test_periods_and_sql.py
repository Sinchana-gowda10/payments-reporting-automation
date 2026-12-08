"""Tests for reporting windows, budget pro-rating, and the SQL window-function queries."""
import pandas as pd
import pytest
from sqlalchemy import create_engine

from src.extract import run_sql
from src.periods import build_period, prorate_monthly


def test_weekly_window_is_7_days_with_aligned_comparisons():
    p = build_period("weekly", "2026-11-30")
    assert p.current.days == 7
    assert p.current.s() == ("2026-11-24", "2026-11-30")
    assert p.prior.s() == ("2026-11-17", "2026-11-23")
    # last year = 52 weeks earlier, so weekdays line up
    assert p.last_year.start.dayofweek == p.current.start.dayofweek


def test_quarterly_window_is_quarter_to_date():
    p = build_period("quarterly", "2026-11-30")
    assert p.current.s() == ("2026-10-01", "2026-11-30")
    assert p.prior.s() == ("2026-07-01", "2026-08-31")      # same 2 months of prior quarter
    assert p.last_year.s() == ("2025-10-01", "2025-11-30")
    assert p.name == "Q4 2026 (QTD)"


def test_budget_prorated_by_days_for_partial_month():
    budget = pd.DataFrame({"month": ["2026-10-01", "2026-11-01"], "budget_revenue": [310.0, 300.0]})
    w = build_period("weekly", "2026-11-30").current        # 24–30 Nov = 7 of 30 days
    out = prorate_monthly(budget, w, ["budget_revenue"])
    assert len(out) == 1                                     # October not in window
    assert out["budget_revenue"].iloc[0] == pytest.approx(300 * 7 / 30)


@pytest.fixture()
def tiny_db(tmp_path):
    """A 3-client, 3-month curated layer with numbers we can check by hand."""
    eng = create_engine(f"sqlite:///{(tmp_path / 't.db').as_posix()}")
    dim = pd.DataFrame({"client_id": ["A", "B", "C"], "client_name": ["A Co", "B Co", "C Co"],
                        "segment": ["Corporate", "Middle Market", "Corporate"],
                        "region": ["North", "South", None], "industry": ["X"] * 3,
                        "relationship_manager": ["RM"] * 3,
                        "onboard_date": ["2020-01-01", "2026-10-15", "2026-11-02"]})
    fact = pd.DataFrame({
        "txn_id": [f"T{i}" for i in range(6)],
        "client_id": ["A", "A", "A", "B", "B", "C"],
        "product": ["ACH"] * 6,
        "txn_date": ["2026-09-10", "2026-10-10", "2026-11-10", "2026-10-20", "2026-11-20", "2026-11-25"],
        "volume_count": [1] * 6, "volume_value": [10.0] * 6,
        "fee_revenue": [100.0, 100.0, 150.0, 50.0, 60.0, 300.0]})
    with eng.begin() as c:
        fact.to_sql("fact_payments", c, index=False)
        dim.to_sql("dim_clients", c, index=False)
    return eng


def test_sql_mom_growth_uses_lag_correctly(tiny_db):
    df = run_sql(tiny_db, "revenue_mom_growth", end="2026-11-30").set_index("month")
    assert df.loc["2026-10", "revenue"] == 150                 # 100 + 50
    assert df.loc["2026-11", "revenue"] == 510                 # 150 + 60 + 300
    assert df.loc["2026-11", "mom_growth_pct"] == pytest.approx((510 - 150) / 150 * 100)
    assert pd.isna(df.loc["2026-09", "mom_growth_pct"])        # no prior month


def test_sql_top_clients_rank_share_and_prior(tiny_db):
    df = run_sql(tiny_db, "top_clients", start="2026-11-01", end="2026-11-30",
                 prev_start="2026-10-01", prev_end="2026-10-31", top_n=2)
    assert list(df["client_id"]) == ["C", "A"]                 # 300 then 150; B (60) cut by top_n
    assert df["share_of_total_pct"].iloc[0] == pytest.approx(300 / 510 * 100)
    assert pd.isna(df["prior_revenue"].iloc[0])                # C had no October revenue
    assert df["prior_revenue"].iloc[1] == 100
