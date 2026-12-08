"""Responsible-AI controls: number verification, privacy guard, fallback behaviour."""
import copy

import pytest

from src import commentary as C
from src.metrics import compute_metrics
from src.periods import build_period

PAYLOAD = {"kpis": [{"id": "REV", "value": 11003650.8, "vs_budget_pct": -0.94, "change_yoy": 9.28}],
           "headline_facts": {"growth_driver_contribution_pct": 57.6, "win_rate_change_pp": 8.57}}


def test_number_check_accepts_rounded_numbers_and_flags_invented_ones():
    text = "Revenue was $11.00M (-0.9% vs budget, +9.3% YoY); RTP drove 58% of growth. Margin hit $12.70M."
    res = {r["text"]: r["verified"] for r in C.check_numbers(text, PAYLOAD)}
    assert res["$11.00M"] and res["0.9%"] and res["9.3%"] and res["58%"]
    assert res["$12.70M"] is False                       # hallucinated -> flagged


def test_number_check_ignores_years_and_flags_wrong_pp():
    res = C.check_numbers("In Nov 2026 win rate rose 8.6pp, not 4.2pp.", PAYLOAD)
    assert [r["text"] for r in res] == ["8.6pp", "4.2pp"]   # 2026 skipped
    assert [r["verified"] for r in res] == [True, False]


def test_number_check_ignores_day_month_dates():
    res = C.check_numbers("Week to 30 Nov 2026 (due Dec 4): revenue $11.00M.", PAYLOAD)
    assert [r["text"] for r in res] == ["$11.00M"]          # "30" and "4" are dates, not KPIs


def test_privacy_guard_blocks_client_level_data():
    leaky = copy.deepcopy(PAYLOAD)
    leaky["note"] = "biggest client C00150 grew"
    with pytest.raises(ValueError, match="client_id"):
        C.assert_no_client_data(leaky)
    with pytest.raises(ValueError, match="name"):
        C.assert_no_client_data({"x": "Copperleaf Trading Corp. grew"}, {"Copperleaf Trading Corp."})
    C.assert_no_client_data(PAYLOAD, {"Copperleaf Trading Corp."})   # clean payload passes


def _metrics(tiny_model, cfg):
    tiny_model["clients"]["relationship_manager"] = "RM Person"
    return compute_metrics(tiny_model, build_period("monthly", "2026-11-30"), cfg)


def test_payload_contains_only_aggregates(tiny_model, cfg):
    m = _metrics(tiny_model, cfg)
    payload = C.build_kpi_payload(m)
    text = str(payload)
    assert "A Co" not in text and "B Co" not in text and "top_clients" not in payload
    C.assert_no_client_data(payload, {"A Co", "B Co"}, {"RM Person"})


def test_no_api_key_uses_rule_based_and_all_numbers_verify(tiny_model, cfg):
    cfg = {**cfg, "env": {**cfg["env"], "anthropic_api_key": ""}}
    c = C.generate_commentary(_metrics(tiny_model, cfg), None, cfg, tiny_model)
    assert c.source == "rule-based"
    assert 4 <= len(c.bullets) <= 5
    assert c.unverified == [] and c.label == "AI-drafted – requires analyst review"


def test_llm_error_falls_back_and_llm_numbers_are_checked(tiny_model, cfg, monkeypatch):
    cfg = {**cfg, "env": {**cfg["env"], "anthropic_api_key": "test-key", "disable_llm": False}}
    m = _metrics(tiny_model, cfg)

    def boom(*a, **k):
        raise ConnectionError("network down")
    monkeypatch.setattr(C, "call_llm", boom)
    c = C.generate_commentary(m, None, cfg, tiny_model)
    assert c.source == "rule-based" and "network down" in c.note

    fake = {"bullets": ["Revenue reached $1,500 (+50.0% YoY).", "Costs jumped to $9.99M."],
            "email_subject": "Summary", "email_body": "Revenue $1,500."}
    monkeypatch.setattr(C, "call_llm", lambda *a, **k: fake)
    c = C.generate_commentary(m, None, cfg, tiny_model)
    assert c.source == "llm"
    assert [n["text"] for n in c.unverified] == ["$9.99M"]   # invented number flagged
