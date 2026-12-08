"""
report_deck.py — 7-slide Quarterly-Business-Review-style deck (python-pptx).

  1 Title                     4 Segment & product performance   7 Actions & next steps
  2 Executive summary         5 Pipeline & growth outlook
  3 Revenue vs budget         6 Risks / variances needing attention

Rules applied on every slide:
  - the title is an INSIGHT HEADLINE built from the numbers (insights.py), not a label
  - same title position, fonts (Calibri) and colours on every content slide
  - charts are the same Plotly figures as the dashboard, exported to PNG (kaleido)
  - footnote "Source: synthetic data; as of <date>" + page number
  - AI-drafted text carries the "requires analyst review" label
"""
from __future__ import annotations

import logging
from pathlib import Path

import pandas as pd
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.util import Emu, Inches, Pt

from src.commentary import Commentary, fmt_money, fmt_pct
from src.metrics import Metrics

log = logging.getLogger(__name__)

FONT = "Calibri"
NAVY = RGBColor(0x0B, 0x3D, 0x63)
INK = RGBColor(0x19, 0x19, 0x19)
INK2 = RGBColor(0x5F, 0x63, 0x68)
TINT = RGBColor(0xEE, 0xF3, 0xF8)       # light navy tint for tiles (the deck's motif)
AMBER = RGBColor(0xF2, 0xA9, 0x00)
WHITE = RGBColor(0xFF, 0xFF, 0xFF)
GRID = RGBColor(0xD9, 0xDE, 0xE4)
RAG_FILL = {"red": RGBColor(0xFD, 0xEC, 0xEA), "amber": RGBColor(0xFF, 0xF4, 0xE5),
            "green": RGBColor(0xE6, 0xF4, 0xEA)}
RAG_TEXT = {"red": RGBColor(0xC6, 0x28, 0x28), "amber": RGBColor(0x8A, 0x5A, 0x00),
            "green": RGBColor(0x1A, 0x7F, 0x37)}
SLIDE_W, SLIDE_H = Inches(13.333), Inches(7.5)
M = Inches(0.5)                          # outer margin
CONTENT_W = SLIDE_W - 2 * M


# ----------------------------------------------------------------------------------
# Small drawing helpers
# ----------------------------------------------------------------------------------
def text_box(slide, x, y, w, h, text="", size=14, bold=False, color=INK, align=PP_ALIGN.LEFT,
             anchor=MSO_ANCHOR.TOP, italic=False, name=None):
    tb = slide.shapes.add_textbox(x, y, w, h)
    if name:
        tb.name = name
    tf = tb.text_frame
    tf.word_wrap = True
    tf.vertical_anchor = anchor
    tf.margin_left = tf.margin_right = Inches(0.02)
    tf.margin_top = tf.margin_bottom = Inches(0.02)
    lines = text if isinstance(text, list) else [text]
    for i, line in enumerate(lines):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.alignment = align
        r = p.add_run()
        r.text = line
        f = r.font
        f.name, f.size, f.bold, f.italic = FONT, Pt(size), bold, italic
        f.color.rgb = color
    return tb


def bullets(slide, x, y, w, h, items, size=14, color=INK, space_after=8):
    tb = slide.shapes.add_textbox(x, y, w, h)
    tf = tb.text_frame
    tf.word_wrap = True
    for i, item in enumerate(items):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.space_after = Pt(space_after)
        # real bullet via paragraph properties (not a literal "•" character)
        pPr = p._p.get_or_add_pPr()
        pPr.set("marL", str(Emu(Inches(0.22))))
        pPr.set("indent", str(-Emu(Inches(0.22))))
        bu = pPr.makeelement("{http://schemas.openxmlformats.org/drawingml/2006/main}buChar", {"char": "•"})
        pPr.append(bu)
        r = p.add_run()
        r.text = item
        r.font.name, r.font.size, r.font.color.rgb = FONT, Pt(size), color
    return tb


def tile(slide, x, y, w, h, label, value, sub=None, sub_color=INK2):
    """KPI tile: light tint rounded card, big number, small label."""
    shp = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, x, y, w, h)
    shp.adjustments[0] = 0.08
    shp.fill.solid()
    shp.fill.fore_color.rgb = TINT
    shp.line.fill.background()
    shp.shadow.inherit = False
    text_box(slide, x + Inches(0.18), y + Inches(0.12), w - Inches(0.36), Inches(0.3), label.upper(),
             size=11, color=INK2, bold=True)
    text_box(slide, x + Inches(0.18), y + Inches(0.42), w - Inches(0.36), Inches(0.6), value,
             size=28, bold=True, color=NAVY)
    if sub:
        text_box(slide, x + Inches(0.18), y + h - Inches(0.45), w - Inches(0.36), Inches(0.35), sub,
                 size=12, color=sub_color)


def table(slide, x, y, w, df: pd.DataFrame, col_widths=None, size=12, row_h=0.34,
          rag_col: str | None = None):
    rows, cols = len(df) + 1, len(df.columns)
    gt = slide.shapes.add_table(rows, cols, x, y, w, Inches(row_h * rows))
    tbl = gt.table
    tbl.first_row = True
    if col_widths:
        total = sum(col_widths)
        for j, cw in enumerate(col_widths):
            tbl.columns[j].width = int(w * cw / total)
    for j, h in enumerate(df.columns):
        cell = tbl.cell(0, j)
        cell.fill.solid()
        cell.fill.fore_color.rgb = NAVY
        _cell_text(cell, str(h), size, WHITE, bold=True)
    for i, (_, r) in enumerate(df.iterrows(), start=1):
        for j, c in enumerate(df.columns):
            cell = tbl.cell(i, j)
            cell.fill.solid()
            cell.fill.fore_color.rgb = WHITE if i % 2 else RGBColor(0xF7, 0xF9, 0xFB)
            val = "" if pd.isna(r[c]) else str(r[c])
            color, bold = INK, False
            if rag_col and c == rag_col:
                key = val.lower()
                cell.fill.fore_color.rgb = RAG_FILL.get(key, WHITE)
                color, bold, val = RAG_TEXT.get(key, INK), True, val.upper()
            _cell_text(cell, val, size, color, bold=bold)
        tbl.rows[i].height = Inches(row_h)
    tbl.rows[0].height = Inches(row_h)
    return gt


def _cell_text(cell, text, size, color, bold=False):
    cell.margin_left = cell.margin_right = Inches(0.06)
    cell.margin_top = cell.margin_bottom = Inches(0.03)
    cell.vertical_anchor = MSO_ANCHOR.MIDDLE
    tf = cell.text_frame
    tf.word_wrap = True
    p = tf.paragraphs[0]
    p.text = ""
    r = p.add_run()
    r.text = text
    r.font.name, r.font.size, r.font.bold, r.font.color.rgb = FONT, Pt(size), bold, color


# ----------------------------------------------------------------------------------
# Deck
# ----------------------------------------------------------------------------------
class Deck:
    def __init__(self, footnote: str, label: str, total: int = 7):
        self.prs = Presentation()
        self.prs.slide_width, self.prs.slide_height = SLIDE_W, SLIDE_H
        self.blank = self.prs.slide_layouts[6]
        self.footnote, self.label, self.total = footnote, label, total
        self.n = 0

    def content_slide(self, headline: str, kicker: str):
        self.n += 1
        s = self.prs.slides.add_slide(self.blank)
        text_box(s, M, Inches(0.3), CONTENT_W, Inches(0.3), kicker.upper(), size=12, bold=True,
                 color=AMBER, name="Kicker")
        t = text_box(s, M, Inches(0.6), CONTENT_W, Inches(0.95), headline, size=26, bold=True,
                     color=NAVY, anchor=MSO_ANCHOR.TOP, name="Title")
        # register as the slide title for accessibility / outline view
        t.name = "Title 1"
        self._footer(s)
        return s

    def _footer(self, s, dark=False):
        c = WHITE if dark else INK2
        text_box(s, M, Inches(7.02), Inches(8), Inches(0.3), self.footnote, size=10, color=c)
        text_box(s, SLIDE_W - M - Inches(1), Inches(7.02), Inches(1), Inches(0.3),
                 f"{self.n} / {self.total}", size=10, color=c, align=PP_ALIGN.RIGHT)

    def save(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        # replace python-pptx's default template metadata (author, description) with our own
        props = self.prs.core_properties
        props.author = props.last_modified_by = "Payments Reporting Automation"
        props.title = "Payments QBR deck (synthetic data)"
        props.subject = self.footnote
        props.comments = "Generated by run_report.py. All data is synthetic."
        props.keywords, props.category = "", ""
        self.prs.save(str(path))


def build_deck(path: Path, m: Metrics, c: Commentary, headlines: dict, risks: list[dict],
               tracker: dict, chart_pngs: dict[str, Path], cfg: dict, run_info: dict) -> Path:
    p = m.period
    as_of = f"{p.as_of:%d %b %Y}"
    deck = Deck(cfg["project"]["footnote"].format(as_of=as_of), c.label)
    k = {x["id"]: x for x in m.kpis}

    # 1 ---------------------------------------------------------------- Title
    deck.n += 1
    s = deck.prs.slides.add_slide(deck.blank)
    bg = s.background.fill
    bg.solid()
    bg.fore_color.rgb = NAVY
    text_box(s, Inches(0.8), Inches(1.4), Inches(11.5), Inches(0.4),
             f"PAYMENTS BUSINESS REVIEW · {p.name.upper()}", size=16, bold=True, color=AMBER)
    t = text_box(s, Inches(0.8), Inches(1.95), Inches(11.5), Inches(2.2), headlines["title"], size=38,
                 bold=True, color=WHITE)
    t.name = "Title 1"
    text_box(s, Inches(0.8), Inches(4.35), Inches(11.5), Inches(0.9),
             [f"Reporting period {p.current.label()}",
              f"Compared with {p.pop_label} ({p.prior.label()}) and YoY ({p.last_year.label()})"],
             size=16, color=RGBColor(0xCF, 0xDC, 0xEA))
    badge = s.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(0.8), Inches(5.55), Inches(5.6), Inches(0.5))
    badge.fill.solid()
    badge.fill.fore_color.rgb = AMBER
    badge.line.fill.background()
    tf = badge.text_frame
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    tf.paragraphs[0].alignment = PP_ALIGN.CENTER
    r = tf.paragraphs[0].add_run()
    r.text = "SYNTHETIC DATA — demonstration only, no real clients"
    r.font.name, r.font.size, r.font.bold, r.font.color.rgb = FONT, Pt(14), True, INK
    text_box(s, Inches(0.8), Inches(6.3), Inches(11), Inches(0.35),
             f"Business Management Reporting · generated {run_info['generated']}", size=12,
             color=RGBColor(0xCF, 0xDC, 0xEA))
    deck._footer(s, dark=True)

    # 2 ---------------------------------------------------------------- Executive summary
    s = deck.content_slide(headlines["exec"], "Executive summary")
    tw, th, gap = Inches(2.6), Inches(1.4), Inches(0.25)
    tiles = [("Fee revenue", fmt_money(k["REV"]["value"]), f"{fmt_pct(k['REV']['vs_budget_pct'])} vs budget"),
             ("YoY growth", fmt_pct(k["REV_YOY"]["value"]), f"{fmt_pct(k['REV_POP']['value'])} {p.pop_label}"),
             ("Operating margin", fmt_pct(k["MARGIN"]["value"], signed=False),
              f"budget {fmt_pct(k['MARGIN']['budget'], signed=False)}"),
             ("Weighted pipeline", fmt_money(k["PIPE_WEIGHTED"]["value"]),
              f"win rate {fmt_pct(k['WIN_RATE']['value'], signed=False)}"),
             ("Active clients", f"{k['ACTIVE']['value']:,.0f}",
              f"{fmt_pct(k['ACTIVE']['yoy_change'])} YoY" if k["ACTIVE"]["yoy_change"] is not None else ""),
             ("New clients onboarded", f"{k['NEW_CLIENTS']['value']:,.0f}",
              f"{k['NEW_CLIENTS']['last_year'] or 0:,.0f} same period last year")]
    for i, (lab, val, sub) in enumerate(tiles):
        x = M + (i % 2) * (tw + gap)
        y = Inches(1.75) + (i // 2) * (th + gap)
        tile(s, x, y, tw, th, lab, val, sub)
    bx = M + 2 * tw + gap + Inches(0.45)
    bw = SLIDE_W - M - bx
    text_box(s, bx, Inches(1.7), bw, Inches(0.35), "Key messages", size=18, bold=True, color=NAVY)
    lab = s.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, bx + Inches(1.75), Inches(1.72),
                             Inches(3.6), Inches(0.32))
    lab.fill.solid()
    lab.fill.fore_color.rgb = RAG_FILL["amber"]
    lab.line.fill.background()
    lr = lab.text_frame.paragraphs[0].add_run()
    lr.text = c.label
    lr.font.name, lr.font.size, lr.font.bold, lr.font.color.rgb = FONT, Pt(11), True, RAG_TEXT["amber"]
    bullets(s, bx, Inches(2.2), bw, Inches(4.3), c.bullets, size=13, space_after=7)
    text_box(s, bx, Inches(6.55), bw, Inches(0.3),
             f"Source: {c.source}{' (' + c.model + ')' if c.model else ''} · {c.check_status}",
             size=10, color=INK2, italic=True)

    # 3 ---------------------------------------------------------------- Revenue vs budget
    s = deck.content_slide(headlines["revenue"], "Revenue vs budget")
    s.shapes.add_picture(str(chart_pngs["trend"]), M, Inches(1.65), width=Inches(8.6))
    cx, cw = M + Inches(8.85), Inches(3.48)
    rev = k["REV"]
    tile(s, cx, Inches(1.7), cw, Inches(1.3), f"Revenue {p.name}", fmt_money(rev["value"]),
         f"budget {fmt_money(rev['budget'])}")
    tile(s, cx, Inches(3.15), cw, Inches(1.3), "Variance vs budget", fmt_money(rev["vs_budget"], signed=True),
         f"{fmt_pct(rev['vs_budget_pct'])} · RAG: {rev['status']}", RAG_TEXT.get(rev["status"], INK2))
    tile(s, cx, Inches(4.6), cw, Inches(1.3), "Growth", f"{fmt_pct(rev['yoy_change'])} YoY",
         f"{fmt_pct(rev['pop_change'])} {p.pop_label}")
    text_box(s, cx, Inches(6.05), cw, Inches(0.8),
             "Budget is pro-rated by day for part-month windows. * marks a month to date.",
             size=11, color=INK2, italic=True)

    # 4 ---------------------------------------------------------------- Segment & product
    s = deck.content_slide(headlines["segment_product"], "Segment & product performance")
    half = (CONTENT_W - Inches(0.3)) / 2
    s.shapes.add_picture(str(chart_pngs["contribution"]), M, Inches(1.6), width=half)
    s.shapes.add_picture(str(chart_pngs["product_vs_budget"]), M + half + Inches(0.3), Inches(1.6), width=half)
    seg = m.tables["by_segment"]
    seg_tbl = pd.DataFrame({
        "Segment": seg["segment"], "Revenue": seg["revenue"].map(fmt_money),
        "Share": seg["share_pct"].map(lambda x: fmt_pct(x, signed=False)),
        "YoY": seg["yoy_pct"].map(fmt_pct), "Vs budget": seg["vs_budget"].map(lambda x: fmt_money(x, signed=True)),
        "Vs budget %": seg["vs_budget_pct"].map(fmt_pct)})
    table(s, M, Inches(5.15), CONTENT_W, seg_tbl, col_widths=[3, 2, 1.5, 1.5, 2, 1.8], size=12, row_h=0.33)

    # 5 ---------------------------------------------------------------- Pipeline & outlook
    s = deck.content_slide(headlines["pipeline"], "Pipeline & growth outlook")
    tw = (CONTENT_W - 3 * Inches(0.25)) / 4
    wr, ad = k["WIN_RATE"], k["AVG_DEAL"]
    for i, (lab, val, sub) in enumerate([
            ("Open pipeline", fmt_money(k["PIPE_OPEN"]["value"]), "Prospect → Negotiation"),
            ("Weighted pipeline", fmt_money(k["PIPE_WEIGHTED"]["value"]), "10% / 30% / 60% by stage"),
            ("Win rate", fmt_pct(wr["value"], signed=False),
             f"{fmt_pct(wr['pop_change'], unit='pp')} {p.pop_label}" if wr["pop_change"] is not None else ""),
            ("Avg won deal", fmt_money(ad["value"]),
             f"{fmt_pct(ad['pop_change'])} {p.pop_label}" if ad["pop_change"] is not None else "")]):
        tile(s, M + i * (tw + Inches(0.25)), Inches(1.65), tw, Inches(1.3), lab, val, sub)
    s.shapes.add_picture(str(chart_pngs["funnel"]), M, Inches(3.15), width=half)
    s.shapes.add_picture(str(chart_pngs["pipeline_product"]), M + half + Inches(0.3), Inches(3.15), width=half)

    # 6 ---------------------------------------------------------------- Risks
    s = deck.content_slide(headlines["risks"], "Risks & variances needing attention")
    rk = pd.DataFrame([{"Area": r["area"], "Issue": r["headline"], "Detail": r["detail"],
                        "RAG": r["rag"], "Proposed next step": r["next_step"]} for r in risks[:7]])
    if rk.empty:
        text_box(s, M, Inches(1.8), CONTENT_W, Inches(0.5), "No material variances this period.", size=16)
    else:
        table(s, M, Inches(1.75), CONTENT_W, rk, col_widths=[1.4, 3.6, 3.4, 0.9, 3.2], size=12,
              row_h=0.52, rag_col="RAG")
    text_box(s, M, Inches(6.45), CONTENT_W, Inches(0.45),
             "RAG: red = beyond tolerance / FAIL, amber = watch / WARN. Data-quality items come from the "
             "automated validation & reconciliation layer.", size=11, color=INK2, italic=True)

    # 7 ---------------------------------------------------------------- Actions
    s = deck.content_slide(headlines["actions"], "Action items & next steps")
    summ = tracker["summary"].head(7)
    ws = pd.DataFrame({"Workstream": summ["workstream"], "Open": summ["open"], "Overdue": summ["overdue"],
                       "Due ≤7d": summ["due_this_week"], "RAG": summ["rag"]})
    lw = Inches(5.2)
    text_box(s, M, Inches(1.65), lw, Inches(0.35), "Workstream status", size=16, bold=True, color=NAVY)
    table(s, M, Inches(2.05), lw, ws, col_widths=[3, 1, 1.2, 1.2, 1.2], size=12, row_h=0.36, rag_col="RAG")
    att = tracker["attention"].head(7)
    at = pd.DataFrame({"Action": att["task"], "Owner": att["owner"],
                       "Due": att["due_date"].dt.strftime("%d %b"), "Status": att["flag"]})
    rx = M + lw + Inches(0.35)
    text_box(s, rx, Inches(1.65), SLIDE_W - M - rx, Inches(0.35), "Needs attention this week",
             size=16, bold=True, color=NAVY)
    table(s, rx, Inches(2.05), SLIDE_W - M - rx, at, col_widths=[4.2, 1.7, 0.9, 1.8], size=11, row_h=0.5)
    text_box(s, M, Inches(6.45), CONTENT_W, Inches(0.45),
             f"Draft follow-up messages prepared for {len(tracker['followups'])} owners (followups.md). "
             f"Tracker: {tracker['counts']['open']} open · {tracker['counts']['overdue']} overdue · "
             f"{tracker['counts']['blocked']} blocked.", size=11, color=INK2, italic=True)

    deck.save(path)
    log.info("Deck (%d slides) -> %s", deck.n, path)
    return path
