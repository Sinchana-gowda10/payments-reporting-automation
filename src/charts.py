"""
charts.py — every chart is defined ONCE here and reused by the HTML dashboard
(interactive) and the PowerPoint deck (PNG via kaleido), so both always match.

Design rules (validated with a colour-blindness checker, see README):
  - data marks use one blue (#2370cd); navy is reserved for titles/branding
  - budget is a neutral grey reference LINE over actual BARS — one y-axis, never two
  - polarity (above/below budget, growth +/-) uses a blue <-> red diverging pair that
    passes colour-blind separation checks, AND every bar carries a signed label,
    so meaning never depends on colour alone
  - ordered stages (funnel) use a single-hue light->dark blue ramp
  - thin marks, hairline grid, selective direct labels, hover tooltips
"""
from __future__ import annotations

import logging
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import plotly.io as pio

log = logging.getLogger(__name__)

FONT = "Calibri, Segoe UI, Arial, sans-serif"
INK, INK_2 = "#191919", "#666666"
GRID, AXIS = "#e7e7e7", "#c2c2c2"
BLUE, RED, GREY = "#2370cd", "#dc3c3d", "#8a8a8a"
NAVY = "#0B3D63"
FUNNEL_RAMP = ["#84b9f3", "#338ced", "#1b64be", "#0e3d7e"]   # validated ordinal ramp


def money_m(x: float) -> str:
    return f"${x / 1e6:,.2f}M" if abs(x) >= 1e6 else f"${x / 1e3:,.0f}K"


def _layout(fig: go.Figure, title: str | None = None, height: int = 380, **kw) -> go.Figure:
    fig.update_layout(
        title=dict(text=title, x=0, xanchor="left", font=dict(size=15, color=NAVY)) if title else None,
        font=dict(family=FONT, size=12, color=INK),
        paper_bgcolor="white", plot_bgcolor="white", height=height,
        margin=dict(l=10, r=20, t=50 if title else 15, b=10),
        hoverlabel=dict(font=dict(family=FONT)), showlegend=kw.pop("showlegend", False),
        legend=dict(orientation="h", y=1.02, x=1, xanchor="right", yanchor="bottom",
                    font=dict(color=INK_2)), **kw)
    fig.update_xaxes(showgrid=False, linecolor=AXIS, tickfont=dict(color=INK_2), automargin=True)
    fig.update_yaxes(gridcolor=GRID, zeroline=False, linecolor=AXIS, tickfont=dict(color=INK_2),
                     automargin=True)
    return fig


# ----------------------------------------------------------------------------------
def revenue_trend_vs_budget(trend: pd.DataFrame, title: str | None = None) -> go.Figure:
    """Monthly actual revenue (bars) vs budget (grey line), one $M axis."""
    t = trend.copy()
    labels = t["month"].dt.strftime("%b %y") + t["is_partial"].map({True: "*", False: ""})
    fig = go.Figure()
    fig.add_bar(x=labels, y=t["txn_revenue"] / 1e6, name="Actual", marker_color=BLUE,
                marker_line_width=0,
                customdata=t[["budget_revenue", "vs_budget_pct"]].assign(b=t["budget_revenue"] / 1e6),
                hovertemplate="<b>%{x}</b><br>Actual $%{y:.2f}M<br>Budget $%{customdata[2]:.2f}M"
                              "<br>vs budget %{customdata[1]:+.1f}%<extra></extra>")
    fig.add_scatter(x=labels, y=t["budget_revenue"] / 1e6, name="Budget", mode="lines",
                    line=dict(color=GREY, width=2), hoverinfo="skip")
    last = t.iloc[-1]                                     # label only the latest month
    fig.add_annotation(x=labels.iloc[-1], y=last["txn_revenue"] / 1e6,
                       text=f"{money_m(last['txn_revenue'])}<br>{last['vs_budget_pct']:+.1f}% vs bud.",
                       showarrow=False, yshift=22, font=dict(size=11, color=INK))
    fig.update_yaxes(title_text="Fee revenue ($M)", rangemode="tozero")
    fig.update_layout(bargap=0.25)
    return _layout(fig, title, showlegend=True)


def ranked_bars(df: pd.DataFrame, dim: str, value: str = "revenue", title: str | None = None,
                height: int = 300) -> go.Figure:
    """One series -> one colour; ranked, largest on top, value at the bar end."""
    d = df.sort_values(value)
    fig = go.Figure(go.Bar(
        x=d[value], y=d[dim], orientation="h", marker_color=BLUE, marker_line_width=0,
        text=[money_m(v) for v in d[value]], textposition="outside", cliponaxis=False,
        textfont=dict(color=INK),
        hovertemplate="<b>%{y}</b><br>%{text}<extra></extra>"))
    fig.update_xaxes(visible=False, range=[0, d[value].max() * 1.22])
    fig.update_yaxes(showgrid=False)
    return _layout(fig, title, height=height, bargap=0.35)


def diverging_bars(df: pd.DataFrame, dim: str, value: str, title: str | None = None,
                   is_pct: bool = True, height: int = 300, hover_extra: str | None = None) -> go.Figure:
    """Signed values (vs budget, growth contribution): blue = positive, red = negative,
    with a signed label on every bar (colour never carries meaning alone)."""
    d = df.dropna(subset=[value]).sort_values(value)
    vals = d[value]
    text = [f"{v:+.1f}%" if is_pct else (("+" if v >= 0 else "-") + money_m(abs(v))) for v in vals]
    fig = go.Figure(go.Bar(
        x=vals, y=d[dim], orientation="h", marker_color=[BLUE if v >= 0 else RED for v in vals],
        marker_line_width=0, text=text, textposition="outside", cliponaxis=False,
        textfont=dict(color=INK),
        hovertemplate="<b>%{y}</b><br>%{text}" + (f"<br>{hover_extra}" if hover_extra else "")
                      + "<extra></extra>"))
    span = max(abs(vals.min()), abs(vals.max()), 1e-9) * 1.35
    fig.update_xaxes(visible=False, range=[-span, span])
    fig.add_vline(x=0, line_color=AXIS, line_width=1)
    return _layout(fig, title, height=height, bargap=0.35)


def pipeline_funnel(stage_tbl: pd.DataFrame, title: str | None = None, height: int = 300) -> go.Figure:
    """Open stages + deals won in the period, light -> dark as deals progress."""
    d = stage_tbl[stage_tbl["stage"].isin(["Prospect", "Proposal", "Negotiation", "Won"])]
    fig = go.Figure(go.Funnel(
        y=d["stage"], x=d["value"], marker=dict(color=FUNNEL_RAMP[:len(d)], line=dict(width=0)),
        text=[f"{money_m(v)} · {int(n)} opps" for v, n in zip(d["value"], d["opportunities"])],
        textinfo="text", textfont=dict(color="white"),
        connector=dict(line=dict(width=0), fillcolor="#eef3f8"),
        hovertemplate="<b>%{y}</b><br>%{text}<extra></extra>"))
    fig.update_traces(textfont_color=["#0b0b0b"] + ["white"] * (len(d) - 1))
    return _layout(fig, title, height=height)


def product_revenue_lines(cube: pd.DataFrame, highlight: str, as_of: pd.Timestamp,
                          title: str | None = None) -> go.Figure:
    """Emphasis chart: the highlighted product in blue, every other product in grey."""
    last = as_of.to_period("M").to_timestamp()
    d = (cube[cube["month"] <= last].groupby(["month", "product"])["txn_revenue"].sum()
            .unstack().tail(18))
    fig = go.Figure()
    for prod in d.columns:
        hi = prod == highlight
        fig.add_scatter(x=d.index.strftime("%b %y"), y=d[prod] / 1e6, name=prod, mode="lines",
                        line=dict(color=BLUE if hi else "#c2c2c2", width=3 if hi else 1.5),
                        hovertemplate=f"<b>{prod}</b><br>%{{x}}: $%{{y:.2f}}M<extra></extra>")
        fig.add_annotation(x=d.index[-1].strftime("%b %y"), y=d[prod].iloc[-1] / 1e6, text=prod,
                           xanchor="left", showarrow=False, xshift=6,
                           font=dict(size=10, color=INK if hi else INK_2))
    fig.update_yaxes(title_text="Fee revenue ($M)", rangemode="tozero")
    fig.update_layout(margin=dict(r=130))
    return _layout(fig, title)


# ----------------------------------------------------------------------------------
def export_pngs(figs: dict[str, go.Figure], out_dir: Path, sizes: dict[str, tuple[int, int]],
                scale: float = 3) -> dict[str, Path]:
    """Export all charts to PNG in ONE browser session (kaleido), for the deck.
    sizes = {name: (width_px, height_px)} — chosen to match the chart's slot on the slide,
    so text keeps a readable size after placement; scale=3 keeps the image sharp."""
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = {name: out_dir / f"{name}.png" for name in figs}
    names = list(figs)
    pio.write_images([figs[n] for n in names], [paths[n] for n in names],
                     width=[sizes[n][0] for n in names], height=[sizes[n][1] for n in names],
                     scale=scale)
    log.info("Exported %d charts to %s", len(paths), out_dir)
    return paths
