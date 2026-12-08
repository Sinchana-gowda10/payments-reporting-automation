"""
report_dashboard.py — a single self-contained HTML dashboard (no server needed).

  - KPI cards with vs-budget / vs-prior arrows (icon + signed text + colour)
  - revenue trend vs budget, revenue by segment & product, vs-budget variance,
    pipeline funnel, top-clients table
  - a SEGMENT FILTER: metrics are pre-computed for "All" and each segment and the
    filter swaps the view in the browser — so the file still works offline, by email
  - every chart has a "View data table" twin (accessibility / exact values)
  - Plotly JS is embedded once, so the file opens anywhere with no internet
"""
from __future__ import annotations

import html
import logging
from pathlib import Path

import pandas as pd
import plotly.io as pio
from plotly.offline import get_plotlyjs

from src import charts
from src.commentary import Commentary, fmt_money, fmt_pct
from src.metrics import Metrics
from src.validation import ValidationOutcome

log = logging.getLogger(__name__)

CARD_KPIS = ["REV", "REV_VAR", "REV_YOY", "VOL_V", "ACTIVE", "NEW_CLIENTS",
             "PIPE_WEIGHTED", "WIN_RATE", "MARGIN", "EXPENSE"]


def _fmt_value(k: dict) -> str:
    v = k["value"]
    if v is None:
        return "n/a"
    if k["unit"] == "$":
        return fmt_money(v)
    if k["unit"] == "%":
        return f"{v:+.1f}%" if k["id"] in ("REV_POP", "REV_YOY") else f"{v:.1f}%"
    return f"{v:,.0f}"


def _delta(change, change_type: str, label: str, higher_is_better: bool, status: str | None = None) -> str:
    if change is None or pd.isna(change):
        return f'<span class="delta neutral">– {label}: n/a</span>'
    unit = "pp" if change_type == "pp" else "%"
    arrow = "▲" if change > 0 else ("▼" if change < 0 else "■")
    good = (change > 0) == higher_is_better
    cls = status if status in ("green", "red", "amber") else ("green" if good else "red")
    if abs(change) < 0.05:
        cls = "neutral"
    word = {"green": "favourable", "red": "unfavourable", "amber": "on plan", "neutral": ""}[cls]
    return (f'<span class="delta {cls}" title="{word}">{arrow} {change:+.1f}{unit} {label}'
            f'<span class="sr"> ({word})</span></span>')


def kpi_cards(m: Metrics) -> str:
    out = []
    for kid in CARD_KPIS:
        k = m.kpi(kid)
        lines = []
        if k["vs_budget_pct"] is not None:
            lines.append(_delta(k["vs_budget_pct"], k["change_type"], "vs budget", k["higher_is_better"], k["status"]))
        if kid not in ("REV_VAR", "REV_YOY") and k["pop_change"] is not None:
            lines.append(_delta(k["pop_change"], k["change_type"], m.period.pop_label, k["higher_is_better"]))
            if k["yoy_change"] is not None:
                lines.append(_delta(k["yoy_change"], k["change_type"], "YoY", k["higher_is_better"]))
        if kid == "REV_VAR":
            lines.append(f'<span class="delta neutral">budget {fmt_money(m.kpi("REV")["budget"])}</span>')
        if kid == "REV_YOY":
            lines.append(f'<span class="delta neutral">vs {fmt_money(m.kpi("REV")["last_year"])} last year</span>')
        if kid.startswith("PIPE"):
            lines.append('<span class="delta neutral">snapshot as of report date</span>')
        out.append(f'<div class="card"><div class="k-name">{html.escape(k["name"])}</div>'
                   f'<div class="k-val">{_fmt_value(k)}</div>{"".join(lines)}</div>')
    return '<div class="cards">' + "".join(out) + "</div>"


def _fig_html(fig, div_id: str) -> str:
    return pio.to_html(fig, include_plotlyjs=False, full_html=False, div_id=div_id,
                       config={"displaylogo": False, "responsive": True,
                               "modeBarButtonsToRemove": ["lasso2d", "select2d"]})


def _table(df: pd.DataFrame, money: list[str] = (), pct: list[str] = ()) -> str:
    d = df.copy()
    for c in money:
        if c in d:
            d[c] = d[c].map(lambda x: fmt_money(x) if pd.notna(x) else "")
    for c in pct:
        if c in d:
            d[c] = d[c].map(lambda x: fmt_pct(x) if pd.notna(x) else "")
    return d.to_html(index=False, classes="tbl", border=0, escape=True)


def _with_table(fig_html: str, table_html: str) -> str:
    return (f'<div class="chart">{fig_html}<details><summary>View data table</summary>'
            f"{table_html}</details></div>")


def segment_view(m: Metrics, key: str) -> str:
    """All charts and cards for one filter value ('all' or a segment)."""
    p = m.period
    trend = m.tables["trend"]
    prod, seg = m.tables["by_product"], m.tables["by_segment"]
    parts = [kpi_cards(m)]

    f1 = charts.revenue_trend_vs_budget(trend, "Monthly fee revenue vs budget ($M)")
    t1 = _table(trend.assign(month=trend["month"].dt.strftime("%b %Y"))[
        ["month", "txn_revenue", "budget_revenue", "vs_budget_pct"]].rename(
        columns={"month": "Month", "txn_revenue": "Actual", "budget_revenue": "Budget", "vs_budget_pct": "Vs budget"}),
        money=["Actual", "Budget"], pct=["Vs budget"])
    parts.append(f'<div class="row one">{_with_table(_fig_html(f1, f"trend-{key}"), t1)}</div>')

    by_dim = "product" if key != "all" else "segment"
    dim_tbl = prod if key != "all" else seg
    f2 = charts.ranked_bars(dim_tbl, by_dim, title=f"Revenue by {by_dim} — {p.name}")
    f3 = charts.diverging_bars(prod, "product", "vs_budget_pct", title="Product revenue vs budget (%)")
    cols = [by_dim, "revenue", "share_pct", "yoy_pct", "vs_budget_pct"]
    t2 = _table(dim_tbl[[c for c in cols if c in dim_tbl]], money=["revenue"],
                pct=["yoy_pct", "vs_budget_pct"])
    t3 = _table(prod[["product", "revenue", "budget", "vs_budget", "vs_budget_pct"]],
                money=["revenue", "budget", "vs_budget"], pct=["vs_budget_pct"])
    parts.append(f'<div class="row">{_with_table(_fig_html(f2, f"dim-{key}"), t2)}'
                 f'{_with_table(_fig_html(f3, f"var-{key}"), t3)}</div>')

    f4 = charts.pipeline_funnel(m.tables["pipeline_stage"], "Pipeline funnel (open + won in period)")
    t4 = _table(m.tables["pipeline_stage"][["stage", "opportunities", "value", "weighted_value"]],
                money=["value", "weighted_value"])
    f5 = charts.diverging_bars(prod, "product", "growth_contribution_pct",
                               title="Share of YoY revenue growth by product (%)")
    t5 = _table(prod[["product", "yoy_change", "yoy_pct", "growth_contribution_pct"]],
                money=["yoy_change"], pct=["yoy_pct", "growth_contribution_pct"])
    parts.append(f'<div class="row">{_with_table(_fig_html(f4, f"funnel-{key}"), t4)}'
                 f'{_with_table(_fig_html(f5, f"contrib-{key}"), t5)}</div>')

    tc = m.tables["top_clients"].copy()
    tc = tc.assign(share=tc["revenue"] / m.kpi("REV")["value"] * 100 if m.kpi("REV")["value"] else 0)
    cols = {"client_name": "Client", "segment": "Segment", "region": "Region", "revenue": "Revenue",
            "prior_revenue": "Prior period", "share": "Share of revenue"}
    tc = tc[[c for c in cols if c in tc]].rename(columns=cols)
    tc["Share of revenue"] = tc["Share of revenue"].map(lambda x: f"{x:.1f}%")
    tc.insert(0, "#", range(1, len(tc) + 1))
    parts.append('<div class="row one"><div class="chart"><h3>Top 10 clients — ' + html.escape(p.name)
                 + "</h3>" + _table(tc, money=["Revenue", "Prior period"])
                 + "</div></div>")
    return "\n".join(parts)


CSS = """
:root{--navy:#0B3D63;--ink:#191919;--ink2:#666;--grid:#e7e7e7;--bg:#f4f6f8;--good:#006c10;--bad:#c62828;--amber:#8a5a00}
*{box-sizing:border-box}body{margin:0;font-family:Calibri,"Segoe UI",Arial,sans-serif;color:var(--ink);background:var(--bg)}
header{background:var(--navy);color:#fff;padding:18px 28px}header h1{margin:0;font-size:22px}
header .sub{opacity:.85;font-size:13px;margin-top:4px}.synthetic{background:#F2A900;color:#0b0b0b;font-weight:700;
padding:2px 8px;border-radius:4px;font-size:12px;margin-left:8px}
main{padding:18px 28px;max-width:1400px;margin:auto}
.filters{display:flex;gap:12px;align-items:center;margin-bottom:14px;flex-wrap:wrap}
.filters select{font:inherit;padding:6px 10px;border:1px solid #c2c2c2;border-radius:6px;background:#fff}
.banner{padding:10px 14px;border-radius:8px;margin-bottom:14px;font-size:14px}
.banner.PASS{background:#E6F4EA;color:#1A7F37}.banner.WARN{background:#FFF4E5;color:#8a5a00}.banner.FAIL{background:#FDECEA;color:#C62828}
.cards{display:grid;grid-template-columns:repeat(5,1fr);gap:12px;margin-bottom:14px}
.card{background:#fff;border-radius:10px;padding:12px 14px;box-shadow:0 0 0 1px rgba(11,11,11,.08)}
.k-name{font-size:12px;color:var(--ink2);text-transform:uppercase;letter-spacing:.03em}
.k-val{font-size:26px;font-weight:700;margin:4px 0;color:var(--navy)}
.delta{display:block;font-size:12.5px;margin-top:2px}.delta.green{color:var(--good)}.delta.red{color:var(--bad)}
.delta.amber{color:var(--amber)}.delta.neutral{color:var(--ink2)}
.row{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-bottom:12px}.row.one{grid-template-columns:1fr}
.chart{background:#fff;border-radius:10px;padding:10px 12px;box-shadow:0 0 0 1px rgba(11,11,11,.08)}
.chart h3{color:var(--navy);font-size:15px;margin:6px 0 10px}
details{font-size:13px;margin-top:4px}summary{cursor:pointer;color:var(--ink2)}
.tbl{border-collapse:collapse;width:100%;font-size:13px;font-variant-numeric:tabular-nums}
.tbl th{background:var(--navy);color:#fff;text-align:left;padding:6px 8px;position:sticky;top:0}
.tbl td{padding:5px 8px;border-bottom:1px solid var(--grid)}.tbl tr:nth-child(even) td{background:#fafbfc}
.commentary{background:#fff;border-radius:10px;padding:12px 16px;margin-bottom:14px;box-shadow:0 0 0 1px rgba(11,11,11,.08)}
.commentary h3{margin:0 0 6px;color:var(--navy);font-size:15px}.label{background:#FFF4E5;color:#8a5a00;padding:2px 8px;
border-radius:4px;font-size:12px;font-weight:700}.commentary li{margin:4px 0}.small{font-size:12px;color:var(--ink2)}
.view{display:none}.view.active{display:block}.sr{position:absolute;left:-9999px}
footer{padding:12px 28px;color:var(--ink2);font-size:12px}
@media(max-width:1000px){.cards{grid-template-columns:repeat(2,1fr)}.row{grid-template-columns:1fr}}
"""


def write_dashboard(path: Path, views: dict[str, Metrics], v: ValidationOutcome, c: Commentary,
                    cfg: dict, headline: str) -> Path:
    m = views["all"]
    p = m.period
    rec = v.reconciliation
    breaks = rec[rec["status"] != "PASS"] if not rec.empty else rec
    brk = "; ".join(f"{r.month:%b %Y} {r.segment} ledger variance {r.variance_pct:+.2f}% ({r.status})"
                    for r in breaks.itertuples())
    counts = v.counts()
    banner = (f'<div class="banner {v.overall_status}"><b>Data validation: {v.overall_status}</b> — '
              f'{counts["PASS"]} pass · {counts["WARN"]} warn · {counts["FAIL"]} fail · '
              f'{len(v.quarantine)} records quarantined{". " + html.escape(brk) if brk else ""}</div>')
    options = "".join(f'<option value="{html.escape(k)}">{"All segments" if k == "all" else html.escape(k)}</option>'
                      for k in views)
    view_html = "".join(f'<section class="view{" active" if k == "all" else ""}" data-key="{html.escape(k)}">'
                        f"{segment_view(mv, 'all' if k == 'all' else k.replace(' ', '-').lower())}</section>"
                        for k, mv in views.items())
    bullets = "".join(f"<li>{html.escape(b)}</li>" for b in c.bullets)
    commentary = (f'<div class="commentary"><h3>Key messages <span class="label">{html.escape(c.label)}</span></h3>'
                  f"<ul>{bullets}</ul><div class='small'>Source: {c.source}"
                  f"{' (' + c.model + ')' if c.model else ''} · {html.escape(c.check_status)} · "
                  f"applies to all segments</div></div>")
    js = """
<script>
const sel=document.getElementById('segment');
sel.addEventListener('change',()=>{document.querySelectorAll('.view').forEach(v=>{
 const on=v.dataset.key===sel.value; v.classList.toggle('active',on);
 if(on){v.querySelectorAll('.plotly-graph-div').forEach(d=>Plotly.Plots.resize(d));}});});
</script>"""
    doc = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Payments Dashboard — {html.escape(p.name)}</title>
<script>{get_plotlyjs()}</script>
<style>{CSS}</style></head>
<body>
<header><h1>Payments Business Dashboard — {html.escape(p.name)}<span class="synthetic">SYNTHETIC DATA</span></h1>
<div class="sub">{html.escape(headline)}</div>
<div class="sub">Period {html.escape(p.current.label())} · compared with {p.pop_label} ({html.escape(p.prior.label())})
 and YoY ({html.escape(p.last_year.label())})</div></header>
<main>
<div class="filters"><label for="segment"><b>Segment</b></label><select id="segment">{options}</select>
<span class="small">Filter applies to cards, charts and tables below.</span></div>
{banner}{commentary}{view_html}
</main>
<footer>{html.escape(cfg["project"]["footnote"].format(as_of=f"{p.as_of:%d %b %Y}"))} ·
{html.escape(cfg["project"]["disclaimer"])}</footer>
{js}
</body></html>"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(doc, encoding="utf-8")
    log.info("Dashboard -> %s (%.1f MB)", path, path.stat().st_size / 1e6)
    return path
