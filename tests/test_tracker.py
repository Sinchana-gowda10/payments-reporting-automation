"""Action tracker: flags, summary and follow-up drafts."""
import pandas as pd

from src.tracker import assess, attention_list, followup_messages, workstream_summary

AS_OF = pd.Timestamp("2026-11-30")


def _tracker():
    return pd.DataFrame({
        "task": ["Overdue task", "Due soon task", "Done task", "Blocked task", "Later task"],
        "owner": ["Ana Lee", "Ana Lee", "Ben Ray", "Ben Ray", "Cy Fox"],
        "workstream": ["Data Quality", "Data Quality", "Pricing", "Pricing", "Pricing"],
        "due_date": pd.to_datetime(["2026-11-25", "2026-12-03", "2026-11-01", "2026-12-20", "2027-01-30"]),
        "status": ["In Progress", "Not Started", "Complete", "Blocked", "In Progress"],
        "priority": ["High", "Medium", "Low", "High", "Low"],
        "last_update": pd.to_datetime(["2026-11-28", "2026-11-29", "2026-10-01", "2026-11-29", "2026-11-29"]),
    })


def test_flags_overdue_due_soon_blocked_and_complete_never_flagged():
    df = assess(_tracker(), AS_OF, due_soon_days=7).set_index("task")
    assert df.loc["Overdue task", "is_overdue"] and df.loc["Overdue task", "flag"] == "OVERDUE 5d"
    assert df.loc["Due soon task", "is_due_soon"] and not df.loc["Due soon task", "is_overdue"]
    assert df.loc["Blocked task", "is_blocked"]
    done = df.loc["Done task"]   # overdue date AND stale update, but complete -> no flags
    assert not (done["is_overdue"] or done["is_stale"] or done["needs_attention"])
    assert not df.loc["Later task", "needs_attention"]


def test_summary_and_attention_order():
    df = assess(_tracker(), AS_OF)
    s = workstream_summary(df).set_index("workstream")
    assert s.loc["Data Quality", "overdue"] == 1 and s.loc["Data Quality", "rag"] == "red"
    assert s.loc["Pricing", "complete"] == 1 and s.loc["Pricing", "blocked"] == 1
    assert list(attention_list(df)["task"]) == ["Overdue task", "Blocked task", "Due soon task"]


def test_followups_only_go_to_owners_with_attention_items():
    msgs = followup_messages(assess(_tracker(), AS_OF), AS_OF)
    assert set(msgs) == {"Ana Lee", "Ben Ray"}               # Cy Fox is on track
    assert "Overdue task" in msgs["Ana Lee"] and "Due soon task" in msgs["Ana Lee"]
    assert "Done task" not in msgs["Ben Ray"] and msgs["Ana Lee"].startswith("Hi Ana,")
