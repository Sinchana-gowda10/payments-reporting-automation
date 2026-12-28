"""Dispute lifecycle, persisted in SQLite.

    OPEN -> ROUTED -> IN_REVIEW -> RESOLVED
                               \\-> REJECTED

Every transition is written to dispute_events with a UTC timestamp.  The SLA due time is
fixed when the dispute is raised (severity -> hours, from audit_rules.yaml).  Re-running the
audit is idempotent: a dispute is keyed on rule + line, so a known failure is not raised twice.
"""
from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pandas as pd

from payaudit.routing import route

OPEN, ROUTED, IN_REVIEW, RESOLVED, REJECTED = "OPEN", "ROUTED", "IN_REVIEW", "RESOLVED", "REJECTED"
STATES = [OPEN, ROUTED, IN_REVIEW, RESOLVED, REJECTED]
CLOSED = {RESOLVED, REJECTED}
TRANSITIONS = {OPEN: {ROUTED}, ROUTED: {IN_REVIEW}, IN_REVIEW: {RESOLVED, REJECTED},
               RESOLVED: set(), REJECTED: set()}
TIMESTAMP_COL = {ROUTED: "routed_at", IN_REVIEW: "review_started_at", RESOLVED: "closed_at",
                 REJECTED: "closed_at"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS disputes (
    dispute_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    dispute_key       TEXT UNIQUE NOT NULL,
    rule_id           TEXT NOT NULL,
    rule_name         TEXT,
    line_ref          TEXT NOT NULL,
    invoice_id        TEXT, vendor TEXT, client_id TEXT, product TEXT, segment TEXT, service_date TEXT,
    billed            REAL, expected REAL, variance REAL, value_at_risk REAL NOT NULL,
    also_failed       TEXT,
    severity          TEXT NOT NULL,
    owner             TEXT,
    routing_reason    TEXT,
    state             TEXT NOT NULL,
    created_at        TEXT NOT NULL,
    routed_at         TEXT, review_started_at TEXT, closed_at TEXT,
    sla_due_at        TEXT NOT NULL,
    resolution_note   TEXT,
    first_run_id      TEXT, last_run_id TEXT
);
CREATE TABLE IF NOT EXISTS dispute_events (
    event_id   INTEGER PRIMARY KEY AUTOINCREMENT,
    dispute_id INTEGER NOT NULL REFERENCES disputes(dispute_id),
    from_state TEXT, to_state TEXT NOT NULL, at TEXT NOT NULL, actor TEXT, note TEXT
);
CREATE INDEX IF NOT EXISTS ix_disputes_state ON disputes(state);
CREATE INDEX IF NOT EXISTS ix_disputes_owner ON disputes(owner);
"""


class TransitionError(ValueError):
    """A state change the lifecycle does not allow."""


def utcnow() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


def iso(ts: datetime) -> str:
    return ts.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(s: str) -> datetime:
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


def sla_due(created: datetime, severity: str, sla_hours: dict) -> datetime:
    return created + timedelta(hours=float(sla_hours[severity]))


def check_transition(current: str, target: str) -> None:
    if target not in TRANSITIONS.get(current, set()):
        raise TransitionError(f"cannot move a dispute from {current} to {target} "
                              f"(allowed: {', '.join(sorted(TRANSITIONS.get(current, set()))) or 'none — closed'})")


class DisputeStore:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)

    def close(self) -> None:
        self.conn.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # ------------------------------------------------------------------ writes
    def _event(self, dispute_id: int, frm: str | None, to: str, at: datetime, actor: str, note: str = "") -> None:
        self.conn.execute("INSERT INTO dispute_events(dispute_id, from_state, to_state, at, actor, note) "
                          "VALUES (?,?,?,?,?,?)", (dispute_id, frm, to, iso(at), actor, note))

    def raise_disputes(self, findings: pd.DataFrame, acfg: dict, run_id: str,
                       now: datetime | None = None) -> dict:
        """Create OPEN disputes for new findings and route them (-> ROUTED). Idempotent."""
        now = now or utcnow()
        known = {r[0] for r in self.conn.execute("SELECT dispute_key FROM disputes")}
        new = findings[~findings["dispute_key"].isin(known)]
        seen_again = findings[findings["dispute_key"].isin(known)]
        with self.conn:
            for f in new.to_dict("records"):
                cur = self.conn.execute(
                    "INSERT INTO disputes(dispute_key, rule_id, rule_name, line_ref, invoice_id, vendor, client_id, "
                    "product, segment, service_date, billed, expected, variance, value_at_risk, also_failed, "
                    "severity, state, created_at, sla_due_at, first_run_id, last_run_id) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (f["dispute_key"], f["rule_id"], f["rule_name"], f["line_ref"], f["invoice_id"], f["vendor"],
                     f["client_id"], f["product"], f["segment"], f["service_date"], _num(f["billed"]),
                     _num(f["expected"]), _num(f["variance"]), float(f["value_at_risk"]), f["also_failed"],
                     f["severity"], OPEN, iso(now), iso(sla_due(now, f["severity"], acfg["sla_hours"])),
                     run_id, run_id))
                did = cur.lastrowid
                self._event(did, None, OPEN, now, "audit", f"raised by {f['rule_id']}")
                queue, why = route(f["rule_owner"], f["value_at_risk"], acfg["routing"])
                self.conn.execute("UPDATE disputes SET state=?, owner=?, routing_reason=?, routed_at=? "
                                  "WHERE dispute_id=?", (ROUTED, queue, why, iso(now), did))
                self._event(did, OPEN, ROUTED, now, "router", f"{queue}: {why}")
            self.conn.executemany("UPDATE disputes SET last_run_id=? WHERE dispute_key=?",
                                  [(run_id, k) for k in seen_again["dispute_key"]])
        return {"new": len(new), "existing": len(seen_again)}

    def transition(self, dispute_id: int, target: str, actor: str = "analyst", note: str = "",
                   now: datetime | None = None) -> dict:
        now = now or utcnow()
        row = self.get(dispute_id)
        if row is None:
            raise KeyError(f"dispute {dispute_id} not found")
        check_transition(row["state"], target)
        with self.conn:
            self.conn.execute(f"UPDATE disputes SET state=?, {TIMESTAMP_COL[target]}=? WHERE dispute_id=?",
                              (target, iso(now), dispute_id))
            if target in CLOSED:
                self.conn.execute("UPDATE disputes SET resolution_note=? WHERE dispute_id=?", (note, dispute_id))
            self._event(dispute_id, row["state"], target, now, actor, note)
        return self.get(dispute_id)

    def resolve(self, dispute_id: int, note: str = "", reject: bool = False, actor: str = "analyst",
                now: datetime | None = None) -> dict:
        """Close a dispute; a ROUTED dispute is moved through IN_REVIEW first (both events recorded)."""
        row = self.get(dispute_id)
        if row is None:
            raise KeyError(f"dispute {dispute_id} not found")
        if row["state"] == ROUTED:
            self.transition(dispute_id, IN_REVIEW, actor, "review started", now)
        return self.transition(dispute_id, REJECTED if reject else RESOLVED, actor, note, now)

    # ------------------------------------------------------------------ reads
    def get(self, dispute_id: int) -> dict | None:
        r = self.conn.execute("SELECT * FROM disputes WHERE dispute_id=?", (dispute_id,)).fetchone()
        return dict(r) if r else None

    def events(self, dispute_id: int) -> list[dict]:
        return [dict(r) for r in self.conn.execute(
            "SELECT * FROM dispute_events WHERE dispute_id=? ORDER BY event_id", (dispute_id,))]

    def frame(self) -> pd.DataFrame:
        return pd.read_sql("SELECT * FROM disputes ORDER BY dispute_id", self.conn)

    def list(self, state: str | None = None, owner: str | None = None, severity: str | None = None,
             rule: str | None = None, limit: int | None = None) -> pd.DataFrame:
        df = self.frame()
        for col, val in [("state", state), ("owner", owner), ("severity", severity), ("rule_id", rule)]:
            if val:
                df = df[df[col] == val]
        return df.head(limit) if limit else df


def _num(x):
    return None if x is None or pd.isna(x) else float(x)


def sla_report(df: pd.DataFrame, now: datetime | None = None) -> dict:
    """SLA position: open disputes past due (breached), closed late, and due within 24h."""
    now = now or utcnow()
    if df.empty:
        return {"as_of": iso(now), "open": 0, "breached": 0, "due_24h": 0, "closed": 0, "closed_late": 0,
                "breached_value": 0.0, "by_owner": [], "by_severity": [], "breached_ids": []}
    d = df.copy()
    due = pd.to_datetime(d["sla_due_at"], utc=True)
    closed_at = pd.to_datetime(d["closed_at"], utc=True)
    is_open = ~d["state"].isin(CLOSED)
    now_ts = pd.Timestamp(now)
    d["breached"] = is_open & (due < now_ts)
    d["due_24h"] = is_open & (due >= now_ts) & (due < now_ts + pd.Timedelta(hours=24))
    d["closed_late"] = ~is_open & (closed_at > due)
    d["is_open"] = is_open

    def group(col):
        g = d.groupby(col).agg(open=("is_open", "sum"), breached=("breached", "sum"),
                               due_24h=("due_24h", "sum"), closed_late=("closed_late", "sum"),
                               value_at_risk=("value_at_risk", "sum")).reset_index()
        g["value_at_risk"] = g["value_at_risk"].round(2)
        return g.astype({c: int for c in ["open", "breached", "due_24h", "closed_late"]}).to_dict("records")

    return {"as_of": iso(now), "open": int(is_open.sum()), "breached": int(d["breached"].sum()),
            "due_24h": int(d["due_24h"].sum()), "closed": int((~is_open).sum()),
            "closed_late": int(d["closed_late"].sum()),
            "breached_value": round(float(d.loc[d["breached"], "value_at_risk"].sum()), 2),
            "by_owner": group("owner"), "by_severity": group("severity"),
            "breached_ids": d.loc[d["breached"], "dispute_id"].astype(int).tolist()[:50]}
