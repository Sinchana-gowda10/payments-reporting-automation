"""
periods.py — turns "--period monthly --as-of 2026-11-30" into exact date windows.

For every report we need three windows:
  current        the period being reported
  prior          the immediately preceding period   (for WoW / MoM / QoQ)
  last_year      the same period one year earlier   (for YoY)

Cadence rules:
  weekly     7 days ending on the as-of date (inclusive). LY = same weekdays 52 weeks earlier.
  monthly    1st of the as-of month -> as-of (month-to-date; a full month if as-of is month-end)
  quarterly  1st of the as-of quarter -> as-of (quarter-to-date)

Budget is monthly, so for windows that cover part of a month we pro-rate it by days
(see prorate_monthly()).
"""
from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

PERIOD_LABEL = {"weekly": ("Week", "WoW"), "monthly": ("Month", "MoM"),
                "quarterly": ("Quarter", "QoQ")}


@dataclass(frozen=True)
class Window:
    start: pd.Timestamp
    end: pd.Timestamp

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1

    def s(self) -> tuple[str, str]:
        """Start/end as 'YYYY-MM-DD' strings (used as SQL parameters)."""
        return self.start.strftime("%Y-%m-%d"), self.end.strftime("%Y-%m-%d")

    def label(self) -> str:
        return f"{self.start:%d %b %Y} – {self.end:%d %b %Y}"


@dataclass(frozen=True)
class ReportingPeriod:
    period: str            # weekly | monthly | quarterly
    as_of: pd.Timestamp
    current: Window
    prior: Window
    last_year: Window

    @property
    def name(self) -> str:
        """Short human name, e.g. 'Nov 2026', 'Q4 2026 (QTD)', 'Week to 30 Nov 2026'."""
        if self.period == "weekly":
            return f"Week to {self.as_of:%d %b %Y}"
        if self.period == "monthly":
            mtd = "" if self.as_of.is_month_end else " (MTD)"
            return f"{self.as_of:%b %Y}{mtd}"
        q = (self.as_of.month - 1) // 3 + 1
        qtd = "" if (self.as_of.is_month_end and self.as_of.month % 3 == 0) else " (QTD)"
        return f"Q{q} {self.as_of.year}{qtd}"

    @property
    def pop_label(self) -> str:
        """Period-over-period abbreviation: WoW, MoM or QoQ."""
        return PERIOD_LABEL[self.period][1]

    @property
    def run_id(self) -> str:
        return f"{self.period}_{self.as_of:%Y-%m-%d}"


def _shift(ts: pd.Timestamp, months: int, keep_month_end: bool) -> pd.Timestamp:
    shifted = ts + pd.DateOffset(months=months)
    return shifted + pd.offsets.MonthEnd(0) if keep_month_end else shifted


def _shift_window(w: Window, months: int) -> Window:
    """Shift a window by N months, keeping 'month-end' windows aligned to month-ends."""
    return Window(_shift(w.start, months, False), _shift(w.end, months, w.end.is_month_end))


def build_period(period: str, as_of: str | pd.Timestamp) -> ReportingPeriod:
    """Create the current / prior / last-year windows for a cadence and as-of date."""
    as_of = pd.Timestamp(as_of).normalize()
    if period == "weekly":
        cur = Window(as_of - pd.Timedelta(days=6), as_of)
        prior = Window(cur.start - pd.Timedelta(days=7), cur.end - pd.Timedelta(days=7))
        ly = Window(cur.start - pd.Timedelta(weeks=52), cur.end - pd.Timedelta(weeks=52))
    elif period == "monthly":
        cur = Window(as_of.replace(day=1), as_of)
        prior = _shift_window(cur, -1)
        ly = _shift_window(cur, -12)
    elif period == "quarterly":
        q_start_month = 3 * ((as_of.month - 1) // 3) + 1
        cur = Window(as_of.replace(month=q_start_month, day=1), as_of)
        prior = _shift_window(cur, -3)
        ly = _shift_window(cur, -12)
    else:
        raise ValueError(f"Unknown period '{period}'. Use weekly, monthly or quarterly.")
    return ReportingPeriod(period, as_of, cur, prior, ly)


def prorate_monthly(df: pd.DataFrame, window: Window, value_cols: list[str],
                    month_col: str = "month") -> pd.DataFrame:
    """Return the rows of a MONTHLY table that overlap the window, with value columns
    scaled by the share of each month's days that fall inside the window.

    Example: weekly window 24–30 Nov covers 7 of November's 30 days,
             so November's budget is multiplied by 7/30.
    """
    out = df.copy()
    m_start = pd.to_datetime(out[month_col])
    m_end = m_start + pd.offsets.MonthEnd(0)
    overlap_start = m_start.where(m_start > window.start, window.start)
    overlap_end = m_end.where(m_end < window.end, window.end)
    overlap_days = (overlap_end - overlap_start).dt.days + 1
    share = (overlap_days.clip(lower=0) / m_end.dt.day).astype(float)
    out = out[share > 0].copy()
    for col in value_cols:
        out[col] = out[col] * share[share > 0]
    out["prorate_share"] = share[share > 0]
    return out
