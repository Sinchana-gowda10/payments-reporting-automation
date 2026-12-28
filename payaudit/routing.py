"""Routing: which owner queue works a dispute.

    value at risk >= high_value_threshold          -> AUDITOR        (second-line review)
    vendor rule and value < small_value_threshold  -> BUSINESS_TEAM  (write-off decision)
    otherwise                                      -> the rule's owner
"""
from __future__ import annotations

VENDOR = "CARRIER/VENDOR"
BUSINESS = "BUSINESS_TEAM"
AUDITOR = "AUDITOR"


def route(rule_owner: str, value_at_risk: float, routing: dict) -> tuple[str, str]:
    """Return (queue, reason)."""
    value = abs(float(value_at_risk or 0))
    high, small = routing["high_value_threshold"], routing["small_value_threshold"]
    if value >= high:
        return AUDITOR, f"value at risk {value:,.2f} >= high-value threshold {high:,.2f}"
    if rule_owner == VENDOR and value < small:
        return BUSINESS, f"vendor dispute below {small:,.2f}: business write-off decision"
    return rule_owner, "rule owner"
