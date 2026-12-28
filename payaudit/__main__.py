"""Command line:  python -m payaudit <command>

    generate-invoices            build data/invoice_lines.csv from the payments database
    audit [--as-of DATE]         run the invoice audit and raise/route disputes
    disputes list [filters]      show disputes
    disputes review <id>         ROUTED -> IN_REVIEW
    disputes resolve <id>        close a dispute (--reject to reject, --note text)
    disputes sla-report          SLA position (breached, due in 24h, closed late)
    dashboard                    build the static ops dashboard
    diagnose                     incident summary from the latest run + logs
    alert-check                  decide whether the latest run needs an alert

Exit codes: 0 ok, 1 run failed / unhealthy, 2 usage error, 3 not found / invalid transition.
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import UTC, datetime

LOG_FORMAT = "%(asctime)s | %(levelname)-7s | %(name)-18s | %(message)s"


def _setup_logging(verbose: bool = False) -> None:
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO, format=LOG_FORMAT,
                        datefmt="%Y-%m-%d %H:%M:%S", stream=sys.stdout, force=True)
    for noisy in ("urllib3", "httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def _now(value: str | None):
    if not value:
        return None
    ts = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return (ts if ts.tzinfo else ts.replace(tzinfo=UTC)).astimezone(UTC)


def _paths():
    from payaudit.config import audit_paths, load_audit_config
    acfg = load_audit_config()
    return acfg, audit_paths(acfg)


def cmd_generate(args) -> int:
    from payaudit.invoices import write_invoice_lines
    from src.config import load_config
    from src.db import get_engine
    from src.extract import run_sql
    acfg, paths = _paths()
    engine = get_engine(load_config())
    tx = run_sql(engine, "raw_transactions")
    clients = set(run_sql(engine, "raw_clients")["client_id"].dropna().astype(str))
    info = write_invoice_lines(tx, acfg, paths.invoice_csv, clients)
    print(json.dumps({k: v for k, v in info.items() if k != "rate_line_ids"}))
    return 0


def cmd_audit(args) -> int:
    from payaudit.runner import run_audit
    acfg, paths = _paths()
    if args.alert_threshold is not None:
        acfg["alerts"]["critical_disputes_threshold"] = args.alert_threshold
    meta = run_audit(args.as_of, acfg=acfg, paths=paths, now=_now(args.now))
    if meta["status"] == "SUCCESS":
        print(f"\nAudit {meta['run_id']}: {meta['lines_audited']:,} lines, {meta['disputes_in_run']} disputes "
              f"({meta['disputes_new']} new, {meta['critical_new']} critical new), value at risk "
              f"${meta['value_at_risk']:,.2f}, SLA breaches {meta['sla']['breached']}, "
              f"{meta['duration_seconds']}s")
        return 0
    return 1


def cmd_disputes(args) -> int:
    from payaudit.disputes import IN_REVIEW, DisputeStore, TransitionError, sla_report
    _, paths = _paths()
    with DisputeStore(paths.db) as store:
        try:
            if args.action == "list":
                df = store.list(args.state, args.owner, args.severity, args.rule, args.limit)
                cols = ["dispute_id", "rule_id", "line_ref", "severity", "owner", "state", "value_at_risk",
                        "sla_due_at"]
                if args.json:
                    print(df.to_json(orient="records", indent=2))
                else:
                    print(df[cols].to_string(index=False) if not df.empty else "no disputes")
                    print(f"\n{len(df)} dispute(s)")
            elif args.action == "review":
                row = store.transition(args.id, IN_REVIEW, args.actor, args.note or "review started", _now(args.now))
                print(f"dispute {row['dispute_id']} -> {row['state']}")
            elif args.action == "resolve":
                row = store.resolve(args.id, args.note or "", args.reject, args.actor, _now(args.now))
                print(f"dispute {row['dispute_id']} -> {row['state']} at {row['closed_at']}")
            elif args.action == "sla-report":
                rep = sla_report(store.frame(), _now(args.now))
                if args.json:
                    print(json.dumps(rep, indent=2))
                else:
                    print(f"SLA report as of {rep['as_of']}: open {rep['open']}, breached {rep['breached']} "
                          f"(${rep['breached_value']:,.2f}), due in 24h {rep['due_24h']}, "
                          f"closed {rep['closed']} ({rep['closed_late']} late)")
                    for row in rep["by_owner"]:
                        print(f"  {row['owner']:<15} open {row['open']:>4}  breached {row['breached']:>4}  "
                              f"due 24h {row['due_24h']:>4}  value ${row['value_at_risk']:>14,.2f}")
                return 1 if args.fail_on_breach and rep["breached"] else 0
        except KeyError as exc:
            print(f"error: {exc.args[0]}", file=sys.stderr)
            return 3
        except TransitionError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 3
    return 0


def cmd_dashboard(args) -> int:
    from payaudit.dashboard import write_dashboard
    _, paths = _paths()
    out = write_dashboard(paths, out_dir=args.out)
    print(f"dashboard -> {out}")
    return 0


def cmd_diagnose(args) -> int:
    from payaudit.diagnose import diagnose, render_text
    _, paths = _paths()
    report = diagnose(paths, log_file=args.log, use_llm=not args.no_llm)
    print(json.dumps(report, indent=2) if args.json else render_text(report))
    if args.out:
        from pathlib import Path
        Path(args.out).write_text(json.dumps(report, indent=2), encoding="utf-8")
    return 0 if report["status"] == "OK" else 1


def cmd_alert_check(args) -> int:
    from payaudit.alerts import alert_decision
    acfg, paths = _paths()
    threshold = args.threshold if args.threshold is not None else acfg["alerts"]["critical_disputes_threshold"]
    decision = alert_decision(paths, threshold, args.health_exit_code, args.mode)
    if args.out:
        from pathlib import Path
        Path(args.out).write_text(decision["markdown"], encoding="utf-8")
    print(json.dumps({k: v for k, v in decision.items() if k != "markdown"}, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m payaudit", description="Invoice audit & dispute workflow.")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("generate-invoices", help="build the invoice file from the payments database")

    a = sub.add_parser("audit", help="run the invoice audit")
    a.add_argument("--as-of", help="YYYY-MM-DD (default from config.yaml)")
    a.add_argument("--alert-threshold", type=int, help="override alerts.critical_disputes_threshold")
    a.add_argument("--now", help=argparse.SUPPRESS)

    d = sub.add_parser("disputes", help="list / review / resolve disputes, SLA report")
    d.add_argument("action", choices=["list", "review", "resolve", "sla-report"])
    d.add_argument("id", nargs="?", type=int)
    d.add_argument("--state"), d.add_argument("--owner"), d.add_argument("--severity"), d.add_argument("--rule")
    d.add_argument("--limit", type=int, default=50)
    d.add_argument("--note", help="resolution / review note")
    d.add_argument("--reject", action="store_true", help="close as REJECTED instead of RESOLVED")
    d.add_argument("--actor", default="analyst")
    d.add_argument("--now", help="evaluate at this UTC time (ISO), e.g. for SLA what-ifs")
    d.add_argument("--json", action="store_true")
    d.add_argument("--fail-on-breach", action="store_true", help="sla-report: exit 1 if any SLA is breached")

    db = sub.add_parser("dashboard", help="build the static ops dashboard")
    db.add_argument("--out", help="output folder (default output/audit/dashboard)")

    g = sub.add_parser("diagnose", help="structured incident summary from the latest run")
    g.add_argument("--log", help="log file to read (default: newest logs/audit_*.log)")
    g.add_argument("--json", action="store_true")
    g.add_argument("--out", help="also write the JSON report to this file")
    g.add_argument("--no-llm", action="store_true", help="skip the optional LLM explanation")

    al = sub.add_parser("alert-check", help="decide whether to raise an alert for the latest run")
    al.add_argument("--threshold", type=int)
    al.add_argument("--health-exit-code", type=int, default=0)
    al.add_argument("--mode", default="scheduled", help="label shown in the alert (scheduled, forced-alert, ...)")
    al.add_argument("--out", help="write the alert markdown to this file")
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _setup_logging(args.verbose)
    if args.command == "disputes" and args.action in ("review", "resolve") and args.id is None:
        parser.error(f"disputes {args.action} needs a dispute id")
    handlers = {"generate-invoices": cmd_generate, "audit": cmd_audit, "disputes": cmd_disputes,
                "dashboard": cmd_dashboard, "diagnose": cmd_diagnose, "alert-check": cmd_alert_check}
    return handlers[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
