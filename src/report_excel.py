"""
report_excel.py — the leadership-ready Excel management report.

Sheets
  Summary          KPI table (per-row number formats, RAG colouring), validation banner,
                   AI-drafted commentary with its review label and number-check result
  Trend            monthly revenue vs budget with LIVE formula columns + native Excel chart
  Breakdowns       segment / product / region tables (vs budget conditional formatting)
  Seg x Product    pivot-style matrix with SUM totals + colour scale
  Region x Month   pivot-style matrix (last 18 months) with SUM totals
  Top Clients      top-10 clients (SQL RANK) with share and prior revenue
  Pipeline         pipeline by stage and by product
  Actions          workstream summary + items needing attention
  Validation       every data check and its status
  Checks           LIVE SUMIFS / SUMPRODUCT / XLOOKUP formulas that re-prove the numbers
  Data_Cube        month x segment x product data the Checks formulas read
  About            definitions, lineage, disclaimer
"""
from __future__ import annotations

import logging
from pathlib import Path

import pandas as pd
from xlsxwriter.utility import xl_col_to_name, xl_rowcol_to_cell

from src.commentary import Commentary
from src.excel_style import ExcelStyler
from src.metrics import Metrics
from src.periods import prorate_monthly
from src.validation import ValidationOutcome

log = logging.getLogger(__name__)

UNIT_FMT = {"$": "money", "#": "int", "%": "pct1"}


def _rename(df: pd.DataFrame, mapping: dict) -> pd.DataFrame:
    return df[[c for c in mapping if c in df.columns]].rename(columns=mapping)


def _rag_rules(xs: ExcelStyler, ws, first_row: int, last_row: int, col: int, tol: float,
               higher_is_better: bool = True):
    """Green above +tol, red below -tol, amber in between (for a % vs budget column)."""
    good, bad = ("good", "bad") if higher_is_better else ("bad", "good")
    ws.conditional_format(first_row, col, last_row, col,
                          {"type": "cell", "criteria": ">", "value": tol, "format": xs.fmt[good]})
    ws.conditional_format(first_row, col, last_row, col,
                          {"type": "cell", "criteria": "<", "value": -tol, "format": xs.fmt[bad]})
    ws.conditional_format(first_row, col, last_row, col,
                          {"type": "cell", "criteria": "between", "minimum": -tol, "maximum": tol,
                           "format": xs.fmt["amber"]})


def write_management_report(path: Path, m: Metrics, v: ValidationOutcome, c: Commentary,
                            tracker: dict, model: dict, cfg: dict, run_info: dict) -> Path:
    p, tol = m.period, cfg["kpis"]["budget_tolerance_pct"]
    path.parent.mkdir(parents=True, exist_ok=True)
    with ExcelStyler(path) as xs:
        F = xs.fmt
        # ============================ SUMMARY ============================
        ws = xs.wb.add_worksheet("Summary")
        ws.hide_gridlines(2)
        ws.set_column("A:A", 30)
        ws.set_column("B:L", 14)
        ws.write("A1", f"Payments Business Management Report — {p.name}", F["title"])
        ws.write("A2", cfg["project"]["disclaimer"], F["subtitle"])
        ws.write("A3", f"Period {p.current.label()}  ·  {p.pop_label} vs {p.prior.label()}  ·  "
                       f"YoY vs {p.last_year.label()}  ·  generated {run_info['generated']}", F["note"])
        counts = v.counts()
        banner = (f"Data validation: {v.overall_status} — {counts['PASS']} PASS · {counts['WARN']} WARN · "
                  f"{counts['FAIL']} FAIL · {len(v.quarantine)} rows quarantined (see Validation sheet)")
        ws.merge_range("A4:L4", banner, F[v.overall_status])

        hdr = ["ID", "KPI", "Unit", "Value", "Prior", "Change vs prior", "Last year", "YoY change",
               "Budget", "Vs budget", "Vs budget %", "Status"]
        r0 = 5
        n = len(m.kpis)
        ws.add_table(r0, 0, r0 + n, len(hdr) - 1, {"name": "tblKPI", "style": "Table Style Medium 2",
                                                    "columns": [{"header": h} for h in hdr]})
        for i, k in enumerate(m.kpis):
            r = r0 + 1 + i
            vf = F[UNIT_FMT[k["unit"]]]
            chg = F["signed_pp"] if k["change_type"] == "pp" else F["signed_pct"]
            vals = [(k["id"], F["text"]), (k["name"], F["text"]), (k["unit"], F["text"]),
                    (k["value"], vf), (k["prior"], vf), (k["pop_change"], chg), (k["last_year"], vf),
                    (k["yoy_change"], chg), (k["budget"], vf),
                    (k["vs_budget"], F["signed_money"] if k["unit"] == "$" else chg),
                    (k["vs_budget_pct"], chg), (k["status"], F["text"])]
            for col, (val, fmt) in enumerate(vals):
                if val is None or (isinstance(val, float) and pd.isna(val)):
                    ws.write_blank(r, col, None, fmt)
                else:
                    ws.write(r, col, val, fmt)
        # RAG: colour Value..Status by the Status text (red/green vs budget)
        rng = (r0 + 1, 3, r0 + n, 11)
        for status, fmt in (("green", "good"), ("red", "bad"), ("amber", "amber")):
            ws.conditional_format(*rng, {"type": "formula",
                                         "criteria": f'=$L{r0 + 2}="{status}"', "format": F[fmt]})
        ws.freeze_panes(r0 + 1, 2)
        ws.set_column("B:B", 30)

        r = r0 + n + 3
        ws.write(r, 0, "Executive commentary", F["label"])
        ws.write(r, 1, f"{c.label}  ·  source: {c.source}"
                       f"{' (' + c.model + ')' if c.model else ''}  ·  prompt {c.prompt_version}", F["amber"])
        for i, b in enumerate(c.bullets):
            ws.merge_range(r + 1 + i, 0, r + 1 + i, 11, f"• {b}", F["wrap"])
            ws.set_row(r + 1 + i, 30)
        r += len(c.bullets) + 1
        ws.write(r, 0, "Number check", F["label"])
        ws.write(r, 1, c.check_status, F["PASS" if not c.unverified else "WARN"])
        for i, u in enumerate(c.unverified):
            ws.write(r + 1 + i, 1, f"⚠ {u['text']} not found in KPI data", F["FAIL"])
        r += len(c.unverified) + 2
        ws.write(r, 0, cfg["project"]["footnote"].format(as_of=f"{p.as_of:%d %b %Y}"), F["note"])

        # ============================ TREND ============================
        t = m.tables["trend"].copy()
        trend = pd.DataFrame({"Month": t["month"], "Revenue": t["txn_revenue"], "Budget": t["budget_revenue"],
                              "Variance": None, "Variance %": None, "Ledger revenue": t["actual_revenue"],
                              "MoM %": t["mom_pct"], "Expense": t["actual_expense"], "Margin %": None})
        ws, (tr0, _, tr1, _) = xs.table_sheet(
            "Trend", trend, table_name="tblTrend",
            formats={"Revenue": "money", "Budget": "money", "Variance": "signed_money",
                     "Variance %": "signed_pct", "Ledger revenue": "money", "MoM %": "signed_pct",
                     "Expense": "money", "Margin %": "pct1"},
            # fully-qualified structured references: tblTrend[@[Col]] -> tblTrend[[#This Row],[Col]]
            formulas={"Variance": "=tblTrend[@[Revenue]]-tblTrend[@[Budget]]",
                      "Variance %": "=IF(tblTrend[@[Budget]]=0,\"\",(tblTrend[@[Revenue]]-tblTrend[@[Budget]])"
                                    "/tblTrend[@[Budget]]*100)",
                      "Margin %": "=IF(tblTrend[@[Revenue]]=0,\"\",(tblTrend[@[Revenue]]-tblTrend[@[Expense]])"
                                  "/tblTrend[@[Revenue]]*100)"},
            widths={"Month": 12})
        _rag_rules(xs, ws, tr0 + 1, tr1, 4, tol)
        ws.write(tr1 + 2, 0, "Variance, Variance % and Margin % are live Excel formulas. "
                             "* = month to date.", F["note"])
        chart = xs.wb.add_chart({"type": "column"})
        chart.add_series({"name": "Actual", "categories": ["Trend", tr0 + 1, 0, tr1, 0],
                          "values": ["Trend", tr0 + 1, 1, tr1, 1], "fill": {"color": "#2370cd"},
                          "gap": 60})
        line = xs.wb.add_chart({"type": "line"})
        line.add_series({"name": "Budget", "categories": ["Trend", tr0 + 1, 0, tr1, 0],
                         "values": ["Trend", tr0 + 1, 2, tr1, 2], "line": {"color": "#8a8a8a", "width": 2}})
        chart.combine(line)
        chart.set_title({"name": "Monthly fee revenue vs budget", "name_font": {"size": 12, "color": "#0B3D63"}})
        chart.set_x_axis({"date_axis": True, "num_format": "mmm yy", "num_font": {"rotation": -45}})
        chart.set_y_axis({"num_format": '$#,##0.0,,"M"', "major_gridlines": {"visible": True,
                          "line": {"color": "#e7e7e7"}}})
        chart.set_legend({"position": "top"})
        chart.set_size({"width": 900, "height": 360})
        ws.insert_chart(tr1 + 4, 0, chart)

        # ============================ BREAKDOWNS ============================
        bmap = {"revenue": "Revenue", "prior": "Prior", "pop_pct": f"{p.pop_label} %",
                "last_year": "Last year", "yoy_pct": "YoY %", "growth_contribution_pct": "Growth contrib. %",
                "share_pct": "Share %", "budget": "Budget", "vs_budget": "Vs budget", "vs_budget_pct": "Vs budget %"}
        bfmt = {"Revenue": "money", "Prior": "money", "Last year": "money", "Budget": "money",
                "Vs budget": "signed_money", f"{p.pop_label} %": "signed_pct", "YoY %": "signed_pct",
                "Growth contrib. %": "pct1", "Share %": "pct1", "Vs budget %": "signed_pct"}
        ws = xs.wb.add_worksheet("Breakdowns")
        ws.write(0, 0, f"Revenue breakdowns — {p.name}", F["title"])
        row = 2
        for key, dim, tname in [("by_segment", "segment", "tblSegment"), ("by_product", "product", "tblProduct"),
                                ("by_region", "region", "tblRegion")]:
            df = _rename(m.tables[key], {dim: dim.title(), **bmap})
            ws, (a, b, c_, d) = xs.table_sheet(None, df, ws=ws, first_row=row, title=f"By {dim}",
                                               formats=bfmt, table_name=tname,
                                               total_row={"Revenue": "sum", "Budget": "sum", "Vs budget": "sum"}
                                               if "Budget" in df else {"Revenue": "sum"})
            if "Vs budget %" in df:
                _rag_rules(xs, ws, a + 1, c_ - 1, list(df.columns).index("Vs budget %"), tol)
            row = c_ + 3
        ws.set_column(0, 0, 24)
        ws.set_column(1, 11, 15)

        # ============================ PIVOTS ============================
        def matrix_sheet(name, mat: pd.DataFrame, title: str, fmt="money"):
            ws = xs.wb.add_worksheet(name)
            ws.write(0, 0, title, F["title"])
            ws.write(1, 0, "Rows and columns total with live SUM formulas.", F["note"])
            r0, c0 = 3, 0
            ws.write(r0, c0, mat.index.name or "", F["header"])
            for j, col in enumerate(mat.columns):
                ws.write(r0, c0 + 1 + j, str(col), F["header"])
            ws.write(r0, c0 + 1 + len(mat.columns), "Total", F["header"])
            for i, (idx, rowv) in enumerate(mat.iterrows()):
                ws.write(r0 + 1 + i, c0, str(idx), F["label"])
                for j, val in enumerate(rowv):
                    ws.write_number(r0 + 1 + i, c0 + 1 + j, float(val), F[fmt])
                first = xl_rowcol_to_cell(r0 + 1 + i, c0 + 1)
                last = xl_rowcol_to_cell(r0 + 1 + i, c0 + len(mat.columns))
                ws.write_formula(r0 + 1 + i, c0 + 1 + len(mat.columns), f"=SUM({first}:{last})", F[fmt],
                                 float(rowv.sum()))
            tr = r0 + 1 + len(mat)
            ws.write(tr, c0, "Total", F["header"])
            for j in range(len(mat.columns) + 1):
                col = xl_col_to_name(c0 + 1 + j)
                ws.write_formula(tr, c0 + 1 + j, f"=SUM({col}{r0 + 2}:{col}{tr})", F[fmt],
                                 float(mat.values.sum() if j == len(mat.columns) else mat.iloc[:, j].sum()))
            ws.conditional_format(r0 + 1, c0 + 1, tr - 1, c0 + len(mat.columns),
                                  {"type": "2_color_scale", "min_color": "#FFFFFF", "max_color": "#84b9f3"})
            ws.set_column(c0, c0, 26)
            ws.set_column(c0 + 1, c0 + len(mat.columns) + 1, 15)
            ws.freeze_panes(r0 + 1, 1)
            return ws, (r0, tr)

        sp = m.tables["seg_prod_matrix"].copy()
        sp.index.name = "Segment \\ Product"
        _, (sp_r0, sp_tr) = matrix_sheet("Seg x Product", sp, f"Fee revenue: segment × product — {p.name}")
        if "region_month" in m.tables:
            rm = m.tables["region_month"].pivot_table(index="region", columns="month", values="fee_revenue",
                                                     aggfunc="sum", fill_value=0.0)
            rm.index.name = "Region \\ Month"
            matrix_sheet("Region x Month", rm, "Fee revenue: region × month (last 18 months)")

        # ============================ TOP CLIENTS / PIPELINE / ACTIONS ============================
        tc = _rename(m.tables["top_clients"], {
            "revenue_rank": "Rank", "client_name": "Client", "segment": "Segment", "region": "Region",
            "relationship_manager": "Relationship manager", "revenue": "Revenue", "prior_revenue": "Prior",
            "share_of_total_pct": "Share %", "products_used": "Products used"})
        xs.table_sheet("Top Clients", tc, table_name="tblTopClients",
                       formats={"Revenue": "money", "Prior": "money", "Share %": "pct1"})

        ws = xs.wb.add_worksheet("Pipeline")
        ws.write(0, 0, f"Sales pipeline — as of {p.as_of:%d %b %Y}", F["title"])
        st = _rename(m.tables["pipeline_stage"], {"stage": "Stage", "opportunities": "Opportunities",
                                                  "value": "Value", "probability": "Probability",
                                                  "weighted_value": "Weighted value"})
        ws, (_, _, end, _) = xs.table_sheet(None, st, ws=ws, first_row=2, title="By stage (Won/Lost = closed in period)",
                                            formats={"Value": "money", "Weighted value": "money",
                                                     "Probability": "pct", "Opportunities": "int"},
                                            table_name="tblPipeStage")
        pbp = _rename(m.tables["pipeline_by_product"], {"product": "Product", "open_value": "Open value",
                                                        "weighted_value": "Weighted value"})
        xs.table_sheet(None, pbp, ws=ws, first_row=end + 3, title="Open pipeline by product",
                       formats={"Open value": "money", "Weighted value": "money"}, table_name="tblPipeProduct")
        ws.set_column(0, 5, 18)

        ws = xs.wb.add_worksheet("Actions")
        ws.write(0, 0, f"Workstreams & actions — as of {p.as_of:%d %b %Y}", F["title"])
        summ = tracker["summary"].rename(columns=lambda s: s.replace("_", " ").title())
        ws, (a, _, end, _) = xs.table_sheet(None, summ, ws=ws, first_row=2, title="Workstream summary",
                                            status_col=None, table_name="tblWorkstreams")
        att = tracker["attention"].rename(columns=lambda s: s.replace("_", " ").title())
        xs.table_sheet(None, att, ws=ws, first_row=end + 3, title="Items needing attention",
                       table_name="tblAttention", widths={"Task": 55, "Flag": 22})
        ws.set_column(0, 0, 55)

        # ============================ VALIDATION ============================
        vt = v.table()[["check_id", "category", "source", "description", "rows_checked", "rows_flagged",
                        "status", "action", "details"]]
        xs.table_sheet("Validation", vt, status_col="status", table_name="tblChecks",
                       formats={"rows_checked": "int", "rows_flagged": "int"},
                       widths={"description": 55, "action": 40, "details": 60})

        # ============================ DATA CUBE ============================
        cube = model["cube"].copy()
        cube = cube[cube["month"] <= p.as_of]
        share = prorate_monthly(cube.reset_index(drop=True), p.current, [])["prorate_share"]
        cube = cube.reset_index(drop=True)
        cube["window_share"] = share.reindex(cube.index).fillna(0.0)
        cube_x = _rename(cube, {"month": "Month", "segment": "Segment", "product": "Product",
                                "txn_revenue": "Txn revenue", "actual_revenue": "Ledger revenue",
                                "budget_revenue": "Budget revenue", "budget_expense": "Budget expense",
                                "actual_expense": "Actual expense", "window_share": "Window share"})
        xs.table_sheet("Data_Cube", cube_x, table_name="tblCube",
                       formats={c_: "money" for c_ in cube_x.columns if "revenue" in c_ or "expense" in c_}
                       | {"Window share": "dec"})

        # ============================ CHECKS (live formulas) ============================
        ws = xs.wb.add_worksheet("Checks")
        ws.hide_gridlines(2)
        ws.write(0, 0, "Formula checks — recalculated by Excel from the tables in this workbook", F["title"])
        ws.write(1, 0, "Each check re-derives a reported number with SUMIFS / SUMPRODUCT / XLOOKUP "
                       "and compares it to the Summary. Change a source cell and the status updates.", F["note"])
        rec_cfg = cfg["validation"]
        params = [("Reconciliation WARN threshold %", rec_cfg["reconciliation_warn_pct"]),
                  ("Reconciliation FAIL threshold %", rec_cfg["reconciliation_fail_pct"]),
                  ("Tie-out tolerance $", 1.0)]
        for i, (k, val) in enumerate(params):
            ws.write(3 + i, 0, k, F["label"])
            ws.write_number(3 + i, 1, val, F["dec"])
        WARN_C, FAIL_C, TOL_C = "$B$4", "$B$5", "$B$6"
        hdr = ["Check", "Reported (Summary)", "Re-derived (formula)", "Difference", "Status", "Formula used"]
        hr = 8
        for j, h in enumerate(hdr):
            ws.write(hr, j, h, F["header"])
        rev, bud = m.kpi("REV"), m.kpi("REV")["budget"]
        sp_total_cell = f"'Seg x Product'!{xl_rowcol_to_cell(sp_tr, len(sp.columns) + 1)}"
        rows = [
            ("Σ segment revenue = KPI revenue", '=XLOOKUP("REV",tblKPI[ID],tblKPI[Value])',
             "=SUM(tblSegment[Revenue])", rev["value"], m.tables["by_segment"]["revenue"].sum()),
            ("Σ product revenue = KPI revenue", '=XLOOKUP("REV",tblKPI[ID],tblKPI[Value])',
             "=SUM(tblProduct[Revenue])", rev["value"], m.tables["by_product"]["revenue"].sum()),
            ("Σ region revenue = KPI revenue", '=XLOOKUP("REV",tblKPI[ID],tblKPI[Value])',
             "=SUM(tblRegion[Revenue])", rev["value"], m.tables["by_region"]["revenue"].sum()),
            ("Segment × product matrix total = KPI revenue", '=XLOOKUP("REV",tblKPI[ID],tblKPI[Value])',
             f"={sp_total_cell}", rev["value"], float(sp.values.sum())),
            ("Pro-rated budget (SUMPRODUCT on Data_Cube) = KPI budget",
             '=XLOOKUP("REV",tblKPI[ID],tblKPI[Budget])',
             "=SUMPRODUCT(tblCube[Budget revenue],tblCube[Window share])", bud,
             float((cube["budget_revenue"] * cube["window_share"]).sum())),
        ]
        if p.period != "weekly":   # whole months -> SUMIFS on month dates ties exactly
            s, e = p.current.start, p.current.end
            rows.append(("Revenue via SUMIFS on Data_Cube months = KPI revenue",
                         '=XLOOKUP("REV",tblKPI[ID],tblKPI[Value])',
                         f'=SUMIFS(tblCube[Txn revenue],tblCube[Month],">="&DATE({s.year},{s.month},{s.day}),'
                         f'tblCube[Month],"<="&DATE({e.year},{e.month},{e.day}))',
                         rev["value"], float(cube.loc[cube["window_share"] > 0, "txn_revenue"].sum())))
        seg_best = m.tables["by_segment"].iloc[0]
        rows.append((f"XLOOKUP: {seg_best['segment']} budget = Σ its Data_Cube budget × share",
                     f'=XLOOKUP("{seg_best["segment"]}",tblSegment[Segment],tblSegment[Budget])',
                     f'=SUMPRODUCT((tblCube[Segment]="{seg_best["segment"]}")*tblCube[Budget revenue]*tblCube[Window share])',
                     seg_best["budget"], seg_best["budget"]))
        r = hr + 1
        for name, f_rep, f_der, v_rep, v_der in rows:
            ws.write(r, 0, name, F["text"])
            ws.write_formula(r, 1, f_rep, F["money"], v_rep)
            ws.write_formula(r, 2, f_der, F["money"], v_der)
            ws.write_formula(r, 3, f"=C{r + 1}-B{r + 1}", F["signed_money"], v_der - v_rep)
            ws.write_formula(r, 4, f'=IF(ABS(D{r + 1})<={TOL_C},"PASS","FAIL")', F["text"],
                             "PASS" if abs(v_der - v_rep) <= 1 else "FAIL")
            ws.write(r, 5, f_der, F["note"])
            r += 1

        # reconciliation re-performed with SUMIFS for the latest closed month
        rec = v.reconciliation
        if not rec.empty:
            last_m = rec["month"].max()
            r += 1
            ws.write(r, 0, f"Reconciliation re-performed with SUMIFS — {last_m:%b %Y} (ledger vs transactions)",
                     F["label"])
            r += 1
            for j, h in enumerate(["Segment", "Txn revenue (SUMIFS)", "Ledger revenue (SUMIFS)",
                                   "Variance %", "Status", "Rule"]):
                ws.write(r, j, h, F["header"])
            d = f"DATE({last_m.year},{last_m.month},1)"
            for row_ in rec[rec["month"] == last_m].itertuples():
                r += 1
                crit = f'tblCube[Month],{d},tblCube[Segment],"{row_.segment}"'
                ws.write(r, 0, row_.segment, F["text"])
                ws.write_formula(r, 1, f"=SUMIFS(tblCube[Txn revenue],{crit})", F["money"], row_.txn_revenue)
                ws.write_formula(r, 2, f"=SUMIFS(tblCube[Ledger revenue],{crit})", F["money"], row_.actual_revenue)
                ws.write_formula(r, 3, f"=(C{r + 1}-B{r + 1})/B{r + 1}*100", F["signed_pct"], row_.variance_pct)
                ws.write_formula(r, 4, f'=IF(ABS(D{r + 1})>{FAIL_C},"FAIL",IF(ABS(D{r + 1})>{WARN_C},"WARN","PASS"))',
                                 F["text"], row_.status)
                ws.write(r, 5, "WARN > B4 %, FAIL > B5 %", F["note"])
        for status in ("PASS", "WARN", "FAIL"):
            ws.conditional_format(hr + 1, 4, r, 4, {"type": "cell", "criteria": "==",
                                                     "value": f'"{status}"', "format": F[status]})
        ws.set_column(0, 0, 58)
        ws.set_column(1, 4, 20)
        ws.set_column(5, 5, 70)

        # ============================ ABOUT ============================
        xs.key_value_sheet("About", "About this report", [
            ("Data", "SYNTHETIC — generated for demonstration; no real clients or institutions"),
            ("Revenue definition", "Σ fee_revenue of validated transactions (see data_dictionary.md)"),
            ("Budget", "Monthly plan, pro-rated by days for part-month windows"),
            ("Ledger revenue", "Finance general-ledger actuals — used for reconciliation only"),
            ("Validation", "Report produced only if no check FAILs (or run with --force)"),
            ("Commentary", c.label),
            ("Lineage", "payments.db + sales_pipeline.csv + finance_budget.xlsx → validation → "
                        "transform → curated SQL layer → metrics → this report"),
            ("Run", run_info.get("run_id", "")), ("Generated", run_info.get("generated", "")),
            ("Code version", run_info.get("git_commit", ""))])
        # Summary first when the file opens
        xs.wb.worksheets()[0].activate()
    log.info("Excel management report -> %s", path)
    return path
