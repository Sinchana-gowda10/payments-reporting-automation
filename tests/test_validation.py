"""Data-quality checks: every injected problem must be caught and handled correctly."""
import pytest

from src.validation import FAIL, PASS, WARN, dq_status, freshness_check, run_quality_checks


def _check(outcome, check_id):
    return next(r for r in outcome.results if r.check_id == check_id)


def test_exact_duplicates_are_counted_and_removed(raw_sources, cfg, today):
    o = run_quality_checks(raw_sources, cfg, today)
    assert _check(o, "TXN-01").rows_flagged == 2
    assert o.clean["transactions"]["txn_id"].is_unique
    assert _check(o, "PIP-01").rows_flagged == 1                    # duplicated opportunity


def test_null_negative_zero_and_orphan_rows_are_quarantined(raw_sources, cfg, today):
    o = run_quality_checks(raw_sources, cfg, today)
    clean_ids = set(o.clean["transactions"]["txn_id"])
    for bad_id in ["T900", "T901", "T902", "T905"]:
        assert bad_id not in clean_ids
    assert _check(o, "TXN-03").rows_flagged == 1                     # null client_id
    assert _check(o, "TXN-05").rows_flagged == 2                     # negative fee + zero value
    assert _check(o, "TXN-08").rows_flagged == 1                     # orphan client
    assert set(o.quarantine["txn_id"].dropna()) >= {"T900", "T901", "T902", "T905"}


def test_invalid_and_future_dates_are_caught(raw_sources, cfg, today):
    o = run_quality_checks(raw_sources, cfg, today)
    assert _check(o, "TXN-06").rows_flagged == 1 and "2026-02-30" in _check(o, "TXN-06").details
    assert _check(o, "TXN-07").rows_flagged == 1                     # 2027-03-01 > run date
    assert _check(o, "PIP-02").rows_flagged == 1                     # null expected_revenue


def test_outlier_is_flagged_but_kept(raw_sources, cfg, today):
    o = run_quality_checks(raw_sources, cfg, today)
    chk = _check(o, "TXN-09")
    assert chk.status == WARN and "T906" in chk.details
    assert "T906" in set(o.clean["transactions"]["txn_id"])          # NOT removed


def test_record_count_balance_and_overall_status(raw_sources, cfg, today):
    o = run_quality_checks(raw_sources, cfg, today)
    assert _check(o, "CTL-01").status == PASS                        # raw = clean + quarantined + dups
    assert o.overall_status == FAIL   # tiny fixture: 6 bad rows of 37 is >2% -> FAIL, as designed


@pytest.mark.parametrize("flagged,total,expected", [(0, 1000, PASS), (5, 1000, WARN), (30, 1000, FAIL)])
def test_dq_status_thresholds(flagged, total, expected):
    assert dq_status(flagged, total, fail_pct=2.0) == expected


@pytest.mark.parametrize("latest,expected", [
    ("2026-11-30", PASS),     # loaded through the as-of date
    ("2026-11-27", WARN),     # partial week: last 3 days not loaded yet
    ("2026-11-20", FAIL),     # nothing in the window -> would publish a $0 pack
])
def test_freshness_check_protects_scheduled_runs(latest, expected):
    chk = freshness_check(latest, "2026-11-24", "2026-11-30")
    assert chk.check_id == "CTL-03" and chk.status == expected
