"""KPI maths: growth, vs-budget variance, pro-rating, growth contribution, pipeline, margin."""
import pandas as pd
import pytest

from src.metrics import compute_metrics, make_kpi, pct_change, rag_status
from src.periods import build_period


def test_pct_change_handles_zero_and_negative_base():
    assert pct_change(110, 100) == pytest.approx(10.0)
    assert pct_change(5, 0) is None
    assert pct_change(-50, -100) == pytest.approx(50.0)     # improved from -100 to -50


def test_kpi_vs_budget_dollars_and_percent_and_pp_for_rates():
    k = make_kpi("REV", "Revenue", "$", 1500, prior=1100, ly=1000, budget=1200)
    assert k["vs_budget"] == 300 and k["vs_budget_pct"] == pytest.approx(25.0)
    assert k["yoy_change"] == pytest.approx(50.0) and k["status"] == "green"
    rate = make_kpi("WR", "Win rate", "%", 60.0, prior=50.0)
    assert rate["pop_change"] == pytest.approx(10.0) and rate["change_type"] == "pp"


@pytest.mark.parametrize("vs_b,chg,hib,expected", [
    (1.5, None, True, "amber"), (-6, None, True, "red"), (4, None, False, "red"),
    (None, 3.0, True, "green"), (None, -0.2, True, "neutral"), (None, None, True, "neutral")])
def test_rag_status(vs_b, chg, hib, expected):
    assert rag_status(vs_b, chg, hib, tolerance_pct=2.0) == expected


def test_monthly_kpis_on_hand_calculated_example(tiny_model, cfg):
    m = compute_metrics(tiny_model, build_period("monthly", "2026-11-30"), cfg)
    rev = m.kpi("REV")
    assert rev["value"] == 1500                                  # 1050 + 450
    assert rev["pop_change"] == pytest.approx((1500 - 1100) / 1100 * 100)
    assert rev["yoy_change"] == pytest.approx(50.0)               # vs 1000
    assert rev["vs_budget_pct"] == pytest.approx((1500 - 1500) / 1500 * 100)
    assert m.kpi("MARGIN")["value"] == pytest.approx((1500 - 900) / 1500 * 100)
    assert m.kpi("NEW_CLIENTS")["value"] == 1                    # B onboarded 10 Nov
    assert m.kpi("WIN_RATE")["value"] == pytest.approx(2 / 3 * 100)
    assert m.kpi("AVG_DEAL")["value"] == pytest.approx(150_000)
    assert m.kpi("PIPE_WEIGHTED")["value"] == pytest.approx(400_000 * 0.30)


def test_growth_contribution_sums_to_100_and_names_driver(tiny_model, cfg):
    m = compute_metrics(tiny_model, build_period("monthly", "2026-11-30"), cfg)
    prod = m.tables["by_product"]
    assert prod["growth_contribution_pct"].sum() == pytest.approx(100.0)
    # YoY change: RTP +450 (new), ACH +50 -> RTP drove 90% of growth
    assert m.facts["growth_driver_product"] == "Real-Time Payments"
    assert m.facts["growth_driver_contribution_pct"] == pytest.approx(90.0)


def test_weekly_budget_is_prorated_by_days(tiny_model, cfg):
    m = compute_metrics(tiny_model, build_period("weekly", "2026-11-30"), cfg)
    assert m.kpi("REV")["budget"] == pytest.approx((1200 + 300) * 7 / 30)
