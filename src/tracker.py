"""
tracker.py — workstream & action-item tracking.

Reads data/action_tracker.xlsx (maintained by the analyst) and, for each run:
  1. flags items: OVERDUE, DUE THIS WEEK, BLOCKED, STALE (no update for N days)
  2. summarises by workstream (for the deck's "Actions & next steps" slide)
  3. drafts a follow-up message per owner -> output/<run>/followups.md

The master tracker is READ-ONLY here: flags are written to a copy in the run folder,
so the analyst's file stays the single source of truth.
"""
from __future__ import annotations

import logging
from pathlib import Path

import pandas as pd

log = logging.getLogger(__name__)

PRIORITY_RANK = {"High": 0, "Medium": 1, "Low": 2}
STALE_DAYS = 10


def load_tracker(path: Path) -> pd.DataFrame:
    df = pd.read_excel(path)
    for col in ("due_date", "last_update"):
        df[col] = pd.to_datetime(df[col])
    return df


def assess(df: pd.DataFrame, as_of: pd.Timestamp, due_soon_days: int = 7,
           stale_days: int = STALE_DAYS) -> pd.DataFrame:
    """Add flag columns. Completed items are never overdue/due/stale."""
    as_of = pd.Timestamp(as_of).normalize()
    out = df.copy()
    open_ = out["status"] != "Complete"
    out["days_to_due"] = (out["due_date"] - as_of).dt.days
    out["is_overdue"] = open_ & (out["due_date"] < as_of)
    out["is_due_soon"] = open_ & out["days_to_due"].between(0, due_soon_days)
    out["is_blocked"] = open_ & (out["status"] == "Blocked")
    out["is_stale"] = open_ & ((as_of - out["last_update"]).dt.days > stale_days)

    def flag(r):
        f = []
        if r.is_overdue:
            f.append(f"OVERDUE {abs(r.days_to_due)}d")
        if r.is_due_soon:
            f.append("DUE TODAY" if r.days_to_due == 0 else f"Due in {r.days_to_due}d")
        if r.is_blocked:
            f.append("BLOCKED")
        if r.is_stale:
            f.append("STALE")
        return ", ".join(f) or ("Done" if r.status == "Complete" else "On track")
    out["flag"] = out.apply(flag, axis=1)
    out["needs_attention"] = out["is_overdue"] | out["is_due_soon"] | out["is_blocked"] | out["is_stale"]
    return out


def workstream_summary(df: pd.DataFrame) -> pd.DataFrame:
    d = df.assign(is_complete=df["status"] == "Complete", is_open=df["status"] != "Complete")
    g = d.groupby("workstream")
    s = pd.DataFrame({
        "items": g.size(),
        "open": g["is_open"].sum(),
        "overdue": g["is_overdue"].sum(),
        "due_this_week": g["is_due_soon"].sum(),
        "blocked": g["is_blocked"].sum(),
        "complete": g["is_complete"].sum(),
    }).astype(int)
    s["rag"] = s.apply(lambda r: "red" if r.overdue or r.blocked else ("amber" if r.due_this_week else "green"),
                       axis=1)
    return s.sort_values(["overdue", "blocked", "due_this_week"], ascending=False).reset_index()


def attention_list(df: pd.DataFrame, limit: int = 8) -> pd.DataFrame:
    """The items leadership should see: overdue first, then blocked, then due soon."""
    a = df[df["needs_attention"]].copy()
    a["_order"] = (~a["is_overdue"]).astype(int) * 2 + (~a["is_blocked"]).astype(int)
    a["_prio"] = a["priority"].map(PRIORITY_RANK)
    a = a.sort_values(["_order", "_prio", "due_date"]).head(limit)
    return a[["task", "owner", "workstream", "due_date", "status", "priority", "flag"]]


def followup_messages(df: pd.DataFrame, as_of: pd.Timestamp) -> dict[str, str]:
    """One polite, specific draft message per owner who has something needing attention."""
    msgs = {}
    for owner, items in df[df["needs_attention"]].groupby("owner"):
        first = owner.split()[0]
        lines = [f"Hi {first},", "",
                 f"Quick check-in on your open actions ahead of this week's report (as of {as_of:%d %b %Y}):", ""]
        for r in items.sort_values("due_date").itertuples():
            ask = ("could you share an updated ETA and what is needed to close it?" if r.is_overdue
                   else "what do you need to unblock it, and who should I escalate to?" if r.is_blocked
                   else "are you still on track for the due date?" if r.is_due_soon
                   else "could you add a quick status update?")
            lines.append(f"- **{r.task}** ({r.workstream}, {r.priority} priority, due {r.due_date:%d %b}) "
                         f"— *{r.flag}*: {ask}")
        lines += ["", "Thanks — a one-line reply is plenty; I'll update the tracker.",
                  "", "— Business Management Reporting"]
        msgs[owner] = "\n".join(lines)
    return msgs


def run_tracker(path: Path, as_of: pd.Timestamp, due_soon_days: int, out_dir: Path | None = None) -> dict:
    df = assess(load_tracker(path), as_of, due_soon_days)
    result = {
        "items": df,
        "summary": workstream_summary(df),
        "attention": attention_list(df),
        "counts": {"total": len(df), "open": int((df["status"] != "Complete").sum()),
                   "overdue": int(df["is_overdue"].sum()), "due_this_week": int(df["is_due_soon"].sum()),
                   "blocked": int(df["is_blocked"].sum()), "stale": int(df["is_stale"].sum())},
        "followups": followup_messages(df, pd.Timestamp(as_of)),
    }
    if out_dir:
        out_dir.mkdir(parents=True, exist_ok=True)
        header = [f"# Draft follow-up messages — as of {pd.Timestamp(as_of):%d %b %Y}",
                  "> Drafts for the analyst to review and send. Generated from data/action_tracker.xlsx.", "",
                  f"**{result['counts']['overdue']} overdue · {result['counts']['due_this_week']} due this week · "
                  f"{result['counts']['blocked']} blocked · {result['counts']['stale']} stale**", ""]
        body = [f"## To: {o}\n\n{m}\n\n---\n" for o, m in result["followups"].items()]
        (out_dir / "followups.md").write_text("\n".join(header + body), encoding="utf-8")
    log.info("Tracker: %s; follow-ups drafted for %d owners", result["counts"], len(result["followups"]))
    return result
