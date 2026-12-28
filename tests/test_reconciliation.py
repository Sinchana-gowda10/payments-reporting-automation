"""Reconciliation (transactions vs finance ledger) and the run-stopping gate."""
import pandas as pd
import pytest

from src.validation import (
    FAIL,
    PASS,
    WARN,
    ValidationFailed,
    ValidationOutcome,
    enforce_gate,
    reconcile,
    sql_tie_out,
    variance_status,
)
from tests.conftest import make_cube

AS_OF = pd.Timestamp("2026-11-30")


@pytest.mark.parametrize("variance,expected", [
    (0.4, PASS), (-0.99, PASS), (1.5, WARN), (-3.2, WARN), (5.0, WARN), (5.01, FAIL), (-8.0, FAIL)])
def test_two_tier_variance_thresholds(variance, expected):
    assert variance_status(variance, warn_pct=1.0, fail_pct=5.0) == expected


def test_three_percent_break_is_warn_and_isolated():
    cube = make_cube([("2026-10-01", "Corporate", 1000, 1000),
                      ("2026-11-01", "Corporate", 1000, 1004),         # +0.4% PASS
                      ("2026-11-01", "Middle Market", 1000, 1032)])    # +3.2% WARN
    rec, results = reconcile(cube, AS_OF, 1.0, 5.0)
    row = rec[(rec["segment"] == "Middle Market")].iloc[0]
    assert row["variance_pct"] == pytest.approx(3.2)
    assert row["status"] == WARN
    assert (rec["status"] == WARN).sum() == 1                          # only that one
    assert results[0].status == WARN and "Middle Market" in results[0].details


def test_variance_above_five_percent_fails_and_stops_the_run():
    cube = make_cube([("2026-11-01", "Corporate", 1000, 1080)])         # +8% -> FAIL
    rec, results = reconcile(cube, AS_OF, 1.0, 5.0)
    assert rec["status"].iloc[0] == FAIL
    outcome = ValidationOutcome(results=results)
    assert outcome.overall_status == FAIL
    with pytest.raises(ValidationFailed, match="REC-01"):
        enforce_gate(outcome, force=False)                             # run stops
    enforce_gate(outcome, force=True)                                  # --force overrides


def test_open_month_is_not_reconciled():
    # as-of mid-November: November is not closed, so it must be excluded
    cube = make_cube([("2026-10-01", "Corporate", 1000, 1000),
                      ("2026-11-01", "Corporate", 500, 1000)])          # part-month vs full ledger
    rec, results = reconcile(cube, pd.Timestamp("2026-11-15"), 1.0, 5.0)
    assert list(rec["month"].dt.month) == [10]
    assert results[0].status == PASS


def test_sql_vs_pandas_tie_out():
    assert sql_tie_out(1000.004, 1000.0).status == PASS
    assert sql_tie_out(1000.50, 1000.0).status == FAIL
