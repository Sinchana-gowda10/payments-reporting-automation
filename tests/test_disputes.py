"""Routing, the dispute state machine, persistence and SLA logic."""
from datetime import timedelta

import pandas as pd
import pytest
from conftest import make_line

from payaudit.disputes import (
    IN_REVIEW,
    OPEN,
    REJECTED,
    RESOLVED,
    ROUTED,
    DisputeStore,
    TransitionError,
    check_transition,
    parse_iso,
    sla_report,
)
from payaudit.invoices import expected_amount
from payaudit.routing import route
from payaudit.rules import AuditContext, evaluate

ROUTING = {"high_value_threshold": 10_000.0, "small_value_threshold": 25.0}
NOW = parse_iso("2026-12-01T09:00:00Z")


# ---------------------------------------------------------------- routing
@pytest.mark.parametrize("owner, value, queue", [
    ("CARRIER/VENDOR", 500.0, "CARRIER/VENDOR"),       # rule owner
    ("CARRIER/VENDOR", 10_000.0, "AUDITOR"),           # at the high-value threshold
    ("BUSINESS_TEAM", 25_000.0, "AUDITOR"),            # any rule, high value
    ("CARRIER/VENDOR", 24.99, "BUSINESS_TEAM"),        # small vendor dispute -> write-off decision
    ("AUDITOR", 5.0, "AUDITOR"),                       # small-value override is vendor-only
    ("BUSINESS_TEAM", 5.0, "BUSINESS_TEAM"),
])
def test_routing_by_rule_and_amount(owner, value, queue):
    assert route(owner, value, ROUTING)[0] == queue


# ---------------------------------------------------------------- state machine
@pytest.mark.parametrize("frm, to", [(OPEN, ROUTED), (ROUTED, IN_REVIEW), (IN_REVIEW, RESOLVED),
                                     (IN_REVIEW, REJECTED)])
def test_allowed_transitions(frm, to):
    check_transition(frm, to)


@pytest.mark.parametrize("frm, to", [(OPEN, IN_REVIEW), (ROUTED, RESOLVED), (RESOLVED, IN_REVIEW),
                                     (REJECTED, RESOLVED), (IN_REVIEW, ROUTED)])
def test_illegal_transitions_raise(frm, to):
    with pytest.raises(TransitionError):
        check_transition(frm, to)


def _findings(acfg, lines):
    df = pd.DataFrame(lines)
    return evaluate(df, AuditContext(acfg=acfg, expected=expected_amount(df, acfg))).findings


@pytest.fixture()
def store(tmp_path):
    with DisputeStore(tmp_path / "disputes.db") as s:
        yield s


@pytest.fixture()
def findings(acfg):
    return _findings(acfg, [
        make_line(line_id="L1", billed_amount=-26.0, source_txn_id="T1"),     # underbilling (MEDIUM)
        make_line(line_id="L2", billed_amount=60.0),                          # overbilling (HIGH)
        make_line(line_id="L3", reference=None),                              # missing ref (LOW)
        make_line(line_id="L4", volume_count=100_000, volume_value=1e8, billed_amount=60_000.0),  # big HIGH
    ])


def test_raise_routes_records_events_and_is_idempotent(store, findings, acfg):
    first = store.raise_disputes(findings, acfg, "run1", NOW)
    assert first == {"new": 4, "existing": 0}
    df = store.frame()
    assert set(df["state"]) == {ROUTED}
    assert df.set_index("line_ref").loc["L4", "owner"] == "AUDITOR"                 # high value
    assert df.set_index("line_ref").loc["L2", "owner"] == "CARRIER/VENDOR"
    ev = store.events(int(df["dispute_id"].iloc[0]))
    assert [(e["from_state"], e["to_state"]) for e in ev] == [(None, OPEN), (OPEN, ROUTED)]
    again = store.raise_disputes(findings, acfg, "run2", NOW + timedelta(days=1))
    assert again == {"new": 0, "existing": 4}
    assert len(store.frame()) == 4 and set(store.frame()["last_run_id"]) == {"run2"}


def test_sla_due_follows_severity(store, findings, acfg):
    store.raise_disputes(findings, acfg, "run1", NOW)
    df = store.frame()
    for row in df.itertuples():
        hours = (parse_iso(row.sla_due_at) - parse_iso(row.created_at)).total_seconds() / 3600
        assert hours == acfg["sla_hours"][row.severity]


def test_review_resolve_and_reject_lifecycle(store, findings, acfg):
    store.raise_disputes(findings, acfg, "run1", NOW)
    ids = store.frame()["dispute_id"].tolist()
    reviewed = store.transition(ids[0], IN_REVIEW, "ana", "checking", NOW + timedelta(hours=1))
    assert reviewed["state"] == IN_REVIEW and reviewed["review_started_at"] == "2026-12-01T10:00:00Z"
    closed = store.resolve(ids[0], "credit note issued", now=NOW + timedelta(hours=2))
    assert closed["state"] == RESOLVED and closed["resolution_note"] == "credit note issued"
    auto = store.resolve(ids[1], "not a defect", reject=True, now=NOW + timedelta(hours=3))  # ROUTED -> ... -> REJECTED
    assert auto["state"] == REJECTED
    assert [e["to_state"] for e in store.events(ids[1])] == [OPEN, ROUTED, IN_REVIEW, REJECTED]
    with pytest.raises(TransitionError):
        store.resolve(ids[0], "again")
    with pytest.raises(KeyError):
        store.resolve(9999)


def test_sla_report_counts_breaches_due_soon_and_late_closures(store, findings, acfg):
    store.raise_disputes(findings, acfg, "run1", NOW)
    df = store.frame().set_index("line_ref")
    rep = sla_report(store.frame(), NOW + timedelta(hours=1))
    assert rep["breached"] == 0 and rep["open"] == 4
    # 80h later: HIGH (72h) disputes breached, MEDIUM (120h) not yet, LOW (240h) not yet
    later = NOW + timedelta(hours=80)
    rep = sla_report(store.frame(), later)
    high = int((store.frame()["severity"] == "HIGH").sum())
    assert rep["breached"] == high
    assert rep["breached_value"] == pytest.approx(store.frame().query("severity == 'HIGH'")["value_at_risk"].sum())
    # closing a breached dispute late moves it from "breached" to "closed_late"
    store.resolve(int(df.loc["L2", "dispute_id"]), "late fix", now=later)
    rep = sla_report(store.frame(), later)
    assert rep["breached"] == high - 1 and rep["closed_late"] == 1
    assert {r["owner"] for r in rep["by_owner"]} <= {"AUDITOR", "BUSINESS_TEAM", "CARRIER/VENDOR"}


def test_sla_report_on_empty_store():
    assert sla_report(pd.DataFrame())["breached"] == 0
