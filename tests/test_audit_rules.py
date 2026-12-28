"""Rules engine, rule config validation and the invoice file (builder + strict loader)."""
import copy

import pandas as pd
import pytest
from conftest import make_line

from payaudit.config import ConfigError, load_audit_config, validate_rules
from payaudit.invoices import (
    INVOICE_COLUMNS,
    SourceSchemaError,
    build_invoice_lines,
    expected_amount,
    load_invoice_lines,
)
from payaudit.rules import AuditContext, evaluate
from payaudit.runner import audit_frames

CLIENTS = {"C1", "C2", "C3"}


def run_rules(lines, acfg, **ctx_kw):
    df = pd.DataFrame(lines)
    ctx = AuditContext(acfg=acfg, expected=expected_amount(df, acfg), **ctx_kw)
    return evaluate(df, ctx)


# ---------------------------------------------------------------- config
def test_rules_file_loads_with_required_fields():
    a = load_audit_config()
    assert len(a["rules"]) == 12
    for r in a["rules"]:
        assert {"id", "description", "severity", "tolerance", "owner"} <= set(r)


@pytest.mark.parametrize("change, message", [
    (lambda r: r.pop("owner"), "missing field"),
    (lambda r: r.update(owner="NOBODY"), "owner"),
    (lambda r: r.update(severity="URGENT"), "severity"),
    (lambda r: r.update(tolerance={"pct": -1}), "tolerance"),
])
def test_invalid_rule_config_is_rejected(change, message):
    a = copy.deepcopy(load_audit_config())
    change(a["rules"][0])
    with pytest.raises(ConfigError, match=message):
        validate_rules(a)


def test_duplicate_rule_id_is_rejected():
    a = copy.deepcopy(load_audit_config())
    a["rules"][1]["id"] = a["rules"][0]["id"]
    with pytest.raises(ConfigError, match="duplicate"):
        validate_rules(a)


# ---------------------------------------------------------------- invoice builder / loader
def test_builder_injects_exact_defect_counts_deterministically(contract_raw, acfg):
    lines, info = build_invoice_lines(contract_raw["transactions"], acfg, CLIENTS)
    again, _ = build_invoice_lines(contract_raw["transactions"], acfg, CLIENTS)
    pd.testing.assert_frame_equal(lines, again)
    assert len(lines) == len(contract_raw["transactions"]) + 2          # + duplicate copies
    assert lines["reference"].isna().sum() == 2
    assert (lines["currency"] == "EUR").sum() == 2
    rate = lines[lines["line_id"].isin(info["rate_line_ids"])]
    assert (rate["billed_amount"] > expected_amount(rate, acfg)).all()   # uplifted rate -> overbilled
    assert list(lines.columns) == INVOICE_COLUMNS


def test_loader_rejects_missing_corrupt_and_non_numeric_files(tmp_path, contract_raw, acfg):
    with pytest.raises(FileNotFoundError):
        load_invoice_lines(tmp_path / "nope.csv")
    lines, _ = build_invoice_lines(contract_raw["transactions"], acfg, CLIENTS)
    bad_header = tmp_path / "bad_header.csv"
    lines.rename(columns={"billed_amount": "amount_billed"}).to_csv(bad_header, index=False)
    with pytest.raises(SourceSchemaError, match="missing column"):
        load_invoice_lines(bad_header)
    empty = tmp_path / "empty.csv"
    empty.write_text("")
    with pytest.raises(SourceSchemaError, match="unreadable"):
        load_invoice_lines(empty)
    text = tmp_path / "text.csv"
    lines.assign(billed_amount="abc").to_csv(text, index=False)
    with pytest.raises(SourceSchemaError, match="non-numeric"):
        load_invoice_lines(text)
    good = tmp_path / "good.csv"
    lines.to_csv(good, index=False)
    assert len(load_invoice_lines(good)) == len(lines)


# ---------------------------------------------------------------- individual rules
def test_clean_line_raises_nothing(acfg):
    res = run_rules([make_line()], acfg)
    assert res.findings.empty and res.lines_audited == 1


@pytest.mark.parametrize("override, rule", [
    ({"billed_amount": 30.0}, "AUD-04"),                                  # overbilled 4.00 (15%)
    ({"billed_amount": 20.0}, "AUD-07"),                                  # underbilled 6.00
    ({"currency": "EUR"}, "AUD-06"),
    ({"reference": None}, "AUD-11"),
    ({"applied_item_rate": 0.30, "billed_amount": 26.0}, "AUD-03"),       # rate off contract
])
def test_each_native_rule_fires_on_its_defect(acfg, override, rule):
    res = run_rules([make_line(**override)], acfg)
    assert res.findings["rule_id"].tolist() == [rule]


def test_tolerance_needs_both_pct_and_abs_exceeded(acfg):
    # +0.90 is 3.5% over expected but under the $1.00 absolute tolerance -> not a dispute
    assert run_rules([make_line(billed_amount=26.90)], acfg).findings.empty
    big = make_line(volume_count=10_000, volume_value=5_000_000.0, billed_amount=2600.0 + 5.0)
    # +5.00 on 2,600 is 0.19% (< 0.5%) -> not a dispute
    assert run_rules([big], acfg).findings.empty


def test_duplicate_invoice_flags_only_the_copy(acfg):
    res = run_rules([make_line(line_id="L1"), make_line(line_id="L2")], acfg)
    assert res.findings["line_ref"].tolist() == ["L2"]
    assert res.findings["rule_id"].tolist() == ["AUD-02"]


def test_most_severe_rule_wins_and_others_are_recorded(acfg):
    # overbilled AND wrong currency AND missing reference: HIGH AUD-04 beats MEDIUM/LOW
    res = run_rules([make_line(billed_amount=40.0, currency="EUR", reference=None)], acfg)
    f = res.findings.iloc[0]
    assert f["rule_id"] == "AUD-04" and f["severity"] == "HIGH"
    assert f["also_failed"] == "AUD-06, AUD-11"
    assert f["value_at_risk"] == pytest.approx(14.0)        # variance basis
    stats = res.rule_stats.set_index("rule_id")
    assert stats.loc["AUD-06", "hits"] == 1 and stats.loc["AUD-06", "disputes"] == 0


def test_billed_value_basis_uses_full_amount(acfg):
    res = run_rules([make_line(currency="EUR")], acfg)
    assert res.findings.iloc[0]["value_at_risk"] == pytest.approx(26.0)


def test_unknown_check_is_an_error(acfg):
    acfg["rules"][0]["check"] = "does_not_exist"
    with pytest.raises(KeyError, match="unknown check"):
        run_rules([make_line()], acfg)


# ---------------------------------------------------------------- reuse of the v1 checks
def test_reused_rules_agree_with_v1_validation(contract_raw, acfg, cfg):
    lines, _ = build_invoice_lines(contract_raw["transactions"], acfg, CLIENTS)
    result, v, _ = audit_frames(contract_raw, lines, cfg, acfg, pd.Timestamp("2026-11-30"))
    flagged = {r.check_id: r.rows_flagged for r in v.results}
    hits = result.rule_stats.set_index("rule_id")["hits"]
    assert hits["AUD-01"] == flagged["TXN-05"]                       # negative / zero
    assert hits["AUD-09"] == flagged["TXN-08"]                       # orphan client
    assert hits["AUD-10"] == flagged["TXN-06"] + flagged["TXN-07"]   # invalid + future date
    assert hits["AUD-05"] == flagged["TXN-09"]                       # IQR outlier
    assert hits["AUD-02"] == flagged["TXN-01"] + 2                   # raw duplicates + injected copies
    # every finding has an owner rule, severity and a non-negative value at risk
    assert result.findings["value_at_risk"].ge(0).all()
    assert result.findings["dispute_key"].is_unique
