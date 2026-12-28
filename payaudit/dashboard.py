"""Static ops dashboard (one self-contained HTML file, no external scripts or fonts).

Reads output/audit/latest_run.json, run_history.csv and disputes.db and writes
output/audit/dashboard/index.html plus the JSON it was built from (for scripted checks).
Charts are inline SVG so the page works offline and on GitHub Pages without a CDN.
"""
from __future__ import annotations

import json
from datetime import UTC, datetime
from html import escape
from pathlib import Path

import pandas as pd

from payaudit.config import SEVERITIES, AuditPaths
from payaudit.disputes import DisputeStore, sla_report
from payaudit.runner import read_history, read_meta

PALETTE = {"CRITICAL": "#B42318", "HIGH": "#D9730D", "MEDIUM": "#B7950B", "LOW": "#5B6B7A",
           "SUCCESS": "#1A7F37", "FAILED": "#B42318", "bar": "#1F5F8B", "line2": "#D9730D"}


def _money(x) -> str:
    try:
        return f"${float(x):,.2f}"
    except (TypeError, ValueError):
        return "–"


def bar_chart(data: dict, title: str, colors: dict | None = None, width: int = 460) -> str:
    """Horizontal bars with value labels; data = {label: value}."""
    if not data:
        return f'<figure class="chart"><figcaption>{escape(title)}</figcaption><p class="muted">No data</p></figure>'
    row_h, label_w, pad = 26, 215, 60
    vmax = max(float(v) for v in data.values()) or 1.0
    h = row_h * len(data) + 10
    bars = []
    for i, (k, v) in enumerate(data.items()):
        w = (width - label_w - pad) * float(v) / vmax
        y = i * row_h + 5
        color = (colors or {}).get(k, PALETTE["bar"])
        val = f"{v:,.0f}" if float(v) >= 100 or float(v) == int(float(v)) else f"{v:,.2f}"
        bars.append(f'<text x="{label_w - 8}" y="{y + 15}" text-anchor="end" class="lbl">{escape(str(k))}</text>'
                    f'<rect x="{label_w}" y="{y + 3}" width="{max(w, 1):.1f}" height="16" rx="2" fill="{color}">'
                    f'<title>{escape(str(k))}: {val}</title></rect>'
                    f'<text x="{label_w + max(w, 1) + 6:.1f}" y="{y + 15}" class="val">{val}</text>')
    return (f'<figure class="chart"><figcaption>{escape(title)}</figcaption>'
            f'<svg viewBox="0 0 {width} {h}" role="img" aria-label="{escape(title)}">{"".join(bars)}</svg></figure>')


def trend_chart(hist: pd.DataFrame, width: int = 940, height: int = 220) -> str:
    """Run-history trend: disputes per run (bars) and duration in seconds (line)."""
    title = "Run history: disputes in run (bars) and duration in seconds (line)"
    if hist.empty:
        return f'<figure class="chart wide"><figcaption>{title}</figcaption><p class="muted">No runs yet</p></figure>'
    h = hist.tail(30).reset_index(drop=True)
    n = len(h)
    left, right, top, bottom = 40, 40, 10, 40
    pw, ph = width - left - right, height - top - bottom
    step = pw / max(n, 1)
    disp = pd.to_numeric(h["disputes_in_run"], errors="coerce").fillna(0)
    dur = pd.to_numeric(h["duration_seconds"], errors="coerce").fillna(0)
    dmax, tmax = max(disp.max(), 1), max(dur.max(), 1)
    parts, pts = [], []
    for i in range(n):
        x = left + i * step
        bh = ph * disp[i] / dmax
        color = PALETTE["FAILED"] if h.loc[i, "status"] != "SUCCESS" else PALETTE["bar"]
        label = f"{h.loc[i, 'run_id']}: {h.loc[i, 'status']}, {int(disp[i])} disputes, {dur[i]:.2f}s"
        bw = min(step * 0.7, 36)
        parts.append(f'<rect x="{x + (step - bw) / 2:.1f}" y="{top + ph - bh:.1f}" width="{bw:.1f}" '
                     f'height="{max(bh, 1):.1f}" fill="{color}" opacity="0.85"><title>{escape(label)}</title></rect>')
        pts.append(f"{x + step / 2:.1f},{top + ph - ph * dur[i] / tmax:.1f}")
        if n <= 12 or i % max(1, n // 8) == 0 or i == n - 1:
            day = str(h.loc[i, "started_at"])[5:16].replace("T", " ")
            parts.append(f'<text x="{x + step / 2:.1f}" y="{height - 22}" text-anchor="middle" class="tick">'
                         f'{escape(day)}</text>')
    parts.append(f'<polyline points="{" ".join(pts)}" fill="none" stroke="{PALETTE["line2"]}" stroke-width="2"/>')
    parts.append(f'<text x="4" y="{top + 10}" class="tick">{int(dmax)}</text>'
                 f'<text x="{width - 4}" y="{top + 10}" text-anchor="end" class="tick">{tmax:.1f}s</text>'
                 f'<line x1="{left}" y1="{top + ph}" x2="{width - right}" y2="{top + ph}" stroke="#C9D1D9"/>')
    return (f'<figure class="chart wide"><figcaption>{title}</figcaption>'
            f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="{title}">{"".join(parts)}</svg></figure>')


def _tile(label: str, value: str, note: str = "", tone: str = "") -> str:
    return (f'<div class="tile {tone}"><div class="tl">{escape(label)}</div><div class="tv">{escape(value)}</div>'
            f'<div class="tn">{escape(note)}</div></div>')


CSS = """
:root{--ink:#1F2933;--muted:#5B6B7A;--line:#D9E0E6;--bg:#F5F7F9}
*{box-sizing:border-box}
body{margin:0;font:14px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;color:var(--ink);background:var(--bg)}
header{background:#0B3D63;color:#fff;padding:18px 28px}
header h1{margin:0;font-size:20px}
header p{margin:4px 0 0;opacity:.85}
main{padding:20px 28px;max-width:1240px;margin:auto}.muted{color:var(--muted)}
.tiles{display:grid;grid-template-columns:repeat(auto-fill,minmax(170px,1fr));gap:12px;margin-bottom:18px}
.tile{background:#fff;border:1px solid var(--line);border-left:5px solid #1F5F8B;border-radius:6px;padding:10px 12px}
.tile.ok{border-left-color:#1A7F37}.tile.bad{border-left-color:#B42318}.tile.warn{border-left-color:#D9730D}
.tl{font-size:12px;color:var(--muted);text-transform:uppercase;letter-spacing:.03em}
.tv{font-size:22px;font-weight:600}
.tn{font-size:12px;color:var(--muted)}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(440px,1fr));gap:14px}
.chart{background:#fff;border:1px solid var(--line);border-radius:6px;margin:0;padding:10px 12px}
.chart.wide{margin-top:14px}
figcaption{font-weight:600;margin-bottom:6px}
svg{width:100%;height:auto}
.lbl,.val,.tick{font-size:12px;fill:var(--ink)}
.tick{fill:var(--muted)}
section{margin-top:18px}h2{font-size:16px;margin:0 0 8px}
table{width:100%;border-collapse:collapse;background:#fff;border:1px solid var(--line)}
th,td{padding:6px 8px;border-bottom:1px solid var(--line);text-align:left;font-size:13px}
th{background:#EEF2F5}
td.num{text-align:right;font-variant-numeric:tabular-nums}
.pill{display:inline-block;padding:1px 8px;border-radius:10px;color:#fff;font-size:12px}
footer{padding:16px 28px;color:var(--muted);font-size:12px}select{font:inherit;padding:3px}
"""

JS = """
document.addEventListener('DOMContentLoaded', function () {
  var sel = document.getElementById('owner-filter');
  var rows = document.querySelectorAll('#top-disputes tbody tr');
  if (sel) {
    sel.addEventListener('change', function () {
      rows.forEach(function (r) { r.style.display = (!sel.value || r.dataset.owner === sel.value) ? '' : 'none'; });
    });
  }
  var age = document.getElementById('age');
  if (age && age.dataset.ts) {
    var mins = Math.round((Date.now() - Date.parse(age.dataset.ts)) / 60000);
    age.textContent = mins < 90 ? mins + ' min ago' : Math.round(mins / 60) + ' h ago';
  }
});
"""


def build_html(meta: dict | None, hist: pd.DataFrame, disputes: pd.DataFrame, sla: dict) -> str:
    gen = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    if not meta:
        body = '<p>No audit run has completed yet. Run <code>scripts/run_audit.sh</code>.</p>'
        return _page(body, gen, "NO DATA")
    status = meta.get("status", "UNKNOWN")
    ok = status == "SUCCESS"
    tiles = [
        _tile("Last run status", status, meta.get("run_id", ""), "ok" if ok else "bad"),
        _tile("Run duration", f"{meta.get('duration_seconds', 0):.2f}s",
              ", ".join(f"{k} {v:.2f}s" for k, v in (meta.get("stage_timings") or {}).items())[:60]),
        _tile("Lines audited", f"{meta.get('lines_audited', 0):,}", f"{meta.get('rules', 0)} rules"),
        _tile("Disputes in run", f"{meta.get('disputes_in_run', 0):,}",
              f"{meta.get('disputes_new', 0)} new, {meta.get('critical_in_run', 0)} critical",
              "warn" if meta.get("disputes_in_run") else "ok"),
        _tile("Value at risk", _money(meta.get("value_at_risk", 0)), "sum over disputes in run"),
        _tile("SLA breaches", f"{sla.get('breached', 0):,}", f"{sla.get('due_24h', 0)} due in 24h",
              "bad" if sla.get("breached") else "ok"),
        _tile("Open disputes", f"{sla.get('open', 0):,}", f"{sla.get('closed', 0)} closed"),
        _tile("Data freshness", f"{meta.get('data_lag_days', '–')} day(s) lag",
              f"latest {meta.get('data_latest_date', '–')}, as-of {meta.get('as_of', '–')}"),
    ]
    if not ok:
        tiles.insert(1, _tile("Failure", meta.get("error_type", ""), f"stage {meta.get('failed_stage', '')}", "bad"))

    by_rule = {f"{r['rule_id']} {r['name']}"[:28]: r["disputes"] for r in meta.get("by_rule", [])}
    charts = [
        bar_chart(by_rule, "Disputes by rule (this run)"),
        bar_chart(meta.get("by_owner", {}), "Disputes by owner queue (this run)"),
        bar_chart(meta.get("by_state", {}), "Disputes by state (all time)"),
        bar_chart({k: meta.get("by_severity", {}).get(k, 0) for k in SEVERITIES},
                  "Disputes by severity (this run)", PALETTE),
        bar_chart({f"{r['rule_id']}": r["value_at_risk"] for r in meta.get("by_rule", []) if r["value_at_risk"]},
                  "Value at risk by rule ($)"),
        bar_chart({r["owner"]: r["breached"] for r in sla.get("by_owner", [])}, "SLA breaches by owner"),
    ]

    owners = sorted(disputes["owner"].dropna().unique()) if not disputes.empty else []
    top = (disputes[~disputes["state"].isin(["RESOLVED", "REJECTED"])]
           .sort_values("value_at_risk", ascending=False).head(25)) if not disputes.empty else disputes
    rows = "".join(
        f'<tr data-owner="{escape(str(r.owner))}"><td>{r.dispute_id}</td><td>{escape(r.rule_id)}</td>'
        f'<td>{escape(str(r.line_ref))}</td>'
        f'<td><span class="pill" style="background:{PALETTE.get(r.severity, "#555")}">'
        f'{escape(r.severity)}</span></td><td>{escape(str(r.owner))}</td><td>{escape(r.state)}</td>'
        f'<td class="num">{_money(r.value_at_risk)}</td><td>{escape(str(r.sla_due_at))}</td></tr>'
        for r in top.itertuples())
    options = "".join(f'<option value="{escape(o)}">{escape(o)}</option>' for o in owners)
    rule_rows = "".join(
        f'<tr><td>{escape(r["rule_id"])}</td><td>{escape(r["name"])}</td><td>{escape(r["severity"])}</td>'
        f'<td>{escape(r["owner"])}</td><td>{escape(r.get("reuses", "") or "–")}</td><td class="num">{r["hits"]}</td>'
        f'<td class="num">{r["disputes"]}</td><td class="num">{_money(r["value_at_risk"])}</td></tr>'
        for r in meta.get("by_rule", []))
    hist_rows = "".join(
        f'<tr><td>{escape(str(r.run_id))}</td><td>{escape(str(r.status))}</td><td class="num">{r.duration_seconds}</td>'
        f'<td class="num">{r.lines_audited if pd.notna(r.lines_audited) else "–"}</td>'
        f'<td class="num">{r.disputes_in_run if pd.notna(r.disputes_in_run) else "–"}</td>'
        f'<td>{escape(str(r.error_type)) if pd.notna(r.error_type) else ""}</td></tr>'
        for r in hist.tail(10).iloc[::-1].itertuples())

    body = f"""
<div class="tiles">{''.join(tiles)}</div>
<div class="grid">{''.join(charts)}</div>
{trend_chart(hist)}
<section><h2>Highest-value open disputes</h2>
<p><label for="owner-filter">Owner queue </label>
<select id="owner-filter"><option value="">All</option>{options}</select></p>
<table id="top-disputes"><thead><tr><th>ID</th><th>Rule</th><th>Line / ref</th><th>Severity</th><th>Owner</th>
<th>State</th><th>Value at risk</th><th>SLA due (UTC)</th></tr></thead><tbody>{rows}</tbody></table></section>
<section><h2>Rules</h2><table><thead><tr><th>Rule</th><th>Name</th><th>Severity</th><th>Owner</th>
<th>Reuses v1 check</th><th>Hits</th><th>Disputes</th><th>Value at risk</th></tr></thead>
<tbody>{rule_rows}</tbody></table></section>
<section><h2>Recent runs</h2><table><thead><tr><th>Run</th><th>Status</th><th>Seconds</th><th>Lines</th>
<th>Disputes</th><th>Error</th></tr></thead><tbody>{hist_rows}</tbody></table></section>"""
    return _page(body, gen, status, meta.get("finished_at", ""))


def _page(body: str, generated: str, status: str, finished: str = "") -> str:
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Invoice Audit Ops Dashboard</title><style>{CSS}</style></head>
<body><header><h1>Invoice Audit Ops Dashboard</h1>
<p>Last run: <strong>{escape(status)}</strong> · finished {escape(finished or '–')} UTC
(<span id="age" data-ts="{escape(finished)}">–</span>) · synthetic data</p></header>
<main>{body}</main>
<footer>Generated {escape(generated)} by payaudit · all data synthetic · no external scripts</footer>
<script>{JS}</script></body></html>"""


def write_dashboard(paths: AuditPaths, out_dir: str | Path | None = None) -> Path:
    out = Path(out_dir) if out_dir else paths.dashboard_dir
    out.mkdir(parents=True, exist_ok=True)
    meta = read_meta(paths)
    hist = read_history(paths)
    if paths.db.exists():
        with DisputeStore(paths.db) as store:
            disputes = store.frame()
    else:
        disputes = pd.DataFrame()
    sla = sla_report(disputes)
    (out / "index.html").write_text(build_html(meta, hist, disputes, sla), encoding="utf-8")
    (out / "latest_run.json").write_text(json.dumps(meta or {}, indent=2, default=str), encoding="utf-8")
    (out / "run_history.json").write_text(hist.to_json(orient="records", indent=2), encoding="utf-8")
    (out / "sla_report.json").write_text(json.dumps(sla, indent=2), encoding="utf-8")
    return out / "index.html"
