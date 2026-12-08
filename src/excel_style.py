"""
excel_style.py — one consistent, leadership-ready look for every Excel file we produce.

Wraps xlsxwriter so report code can say "write this DataFrame as a formatted Excel
Table" in one line. Every table gets:
  - a real Excel Table (filter buttons, banded rows, structured references),
  - consistent number formats ($, %, counts, dates),
  - a frozen header row,
  - sensible column widths,
  - optional PASS / WARN / FAIL colouring on a status column.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import xlsxwriter

from src.config import load_config

STATUS_COLOURS = {"PASS": ("#E6F4EA", "#1A7F37"), "WARN": ("#FFF4E5", "#B26A00"),
                  "FAIL": ("#FDECEA", "#C62828")}


class ExcelStyler:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.brand = load_config()["brand"]
        # use_future_functions: writes XLOOKUP etc. with the _xlfn prefix Excel 365 expects
        self.wb = xlsxwriter.Workbook(str(self.path), {"nan_inf_to_errors": True,
                                                       "use_future_functions": True})
        b, font = self.brand, self.brand["font"]
        base = {"font_name": font, "font_size": 10}
        self.fmt = {
            "title": self.wb.add_format({**base, "bold": True, "font_size": 16, "font_color": b["primary"]}),
            "subtitle": self.wb.add_format({**base, "italic": True, "font_color": b["neutral"]}),
            "header": self.wb.add_format({**base, "bold": True, "font_color": "white",
                                          "bg_color": b["primary"], "border": 1}),
            "label": self.wb.add_format({**base, "bold": True}),
            "text": self.wb.add_format({**base, "text_wrap": False, "valign": "top"}),
            "wrap": self.wb.add_format({**base, "text_wrap": True, "valign": "top"}),
            "money": self.wb.add_format({**base, "num_format": "$#,##0"}),
            "money_k": self.wb.add_format({**base, "num_format": '$#,##0.0,"K"'}),
            "money_m": self.wb.add_format({**base, "num_format": '$#,##0.00,,"M"'}),
            "int": self.wb.add_format({**base, "num_format": "#,##0"}),
            "dec": self.wb.add_format({**base, "num_format": "#,##0.00"}),
            "pct": self.wb.add_format({**base, "num_format": "0.0%"}),            # 0.123 -> 12.3%
            "pct_plain": self.wb.add_format({**base, "num_format": '0.00"%"'}),   # 12.3 -> 12.30%
            "pct1": self.wb.add_format({**base, "num_format": '0.0"%"'}),         # 12.3 -> 12.3%
            "signed_pct": self.wb.add_format({**base, "num_format": '+0.0"%";-0.0"%";0.0"%"'}),
            "signed_pp": self.wb.add_format({**base, "num_format": '+0.0" pp";-0.0" pp";0.0" pp"'}),
            "signed_money": self.wb.add_format({**base, "num_format": '+$#,##0;-$#,##0;$0'}),
            "date": self.wb.add_format({**base, "num_format": "dd-mmm-yyyy"}),
            "note": self.wb.add_format({**base, "italic": True, "font_size": 9,
                                        "font_color": b["neutral"]}),
        }
        for status, (bg, fg) in STATUS_COLOURS.items():
            self.fmt[status] = self.wb.add_format({**base, "bold": True, "bg_color": bg,
                                                   "font_color": fg})
        self.fmt["good"] = self.wb.add_format({"bg_color": "#E6F4EA", "font_color": b["positive"]})
        self.fmt["bad"] = self.wb.add_format({"bg_color": "#FDECEA", "font_color": b["negative"]})
        self.fmt["amber"] = self.wb.add_format({"bg_color": "#FFF4E5", "font_color": "#B26A00"})

    # context-manager support: "with ExcelStyler(path) as xs:" closes the file safely
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.wb.close()

    # ------------------------------------------------------------------
    def key_value_sheet(self, name: str, title: str, rows: list[tuple], status_cell_row=None,
                        subtitle: str | None = None):
        ws = self.wb.add_worksheet(name)
        ws.hide_gridlines(2)
        ws.write(0, 0, title, self.fmt["title"])
        ws.write(1, 0, subtitle or load_config()["project"]["disclaimer"], self.fmt["subtitle"])
        for i, (k, v) in enumerate(rows):
            r = 3 + i
            ws.write(r, 0, k, self.fmt["label"])
            fmt = self.fmt.get(str(v)) if status_cell_row == i else self.fmt["text"]
            ws.write(r, 1, v, fmt)
        ws.set_column(0, 0, 30)
        ws.set_column(1, 1, 60)
        return ws

    def table_sheet(self, name: str, df: pd.DataFrame, status_col: str | None = None,
                    formats: dict[str, str] | None = None, widths: dict[str, int] | None = None,
                    title: str | None = None, ws=None, first_row: int = 0, first_col: int = 0,
                    table_name: str | None = None, total_row: dict[str, str] | None = None,
                    formulas: dict[str, str] | None = None):
        """Write df as an Excel Table. Returns (worksheet, (first_row, first_col, last_row, last_col)).
        formulas: {column: "=[@Revenue]-[@Budget]"} -> a LIVE calculated column (structured refs)."""
        formats, widths, formulas = formats or {}, widths or {}, formulas or {}
        ws = ws or self.wb.add_worksheet(name)
        r0 = first_row
        if title:
            ws.write(r0, first_col, title, self.fmt["label"])
            r0 += 1
        df = df.reset_index(drop=True)
        if df.empty:
            ws.write(r0, first_col, "No rows.", self.fmt["note"])
            return ws, (r0, first_col, r0, first_col)

        columns = []
        for c in df.columns:
            col = {"header": str(c)}
            f = formats.get(c)
            if f is None and pd.api.types.is_datetime64_any_dtype(df[c]):
                f = "date"
            if f:
                col["format"] = self.fmt[f]
            if c in formulas:
                col["formula"] = formulas[c]
            if total_row and c in total_row:
                col["total_function"] = total_row[c]
            elif total_row and c == df.columns[0]:
                col["total_string"] = "Total"
            columns.append(col)

        # xlsxwriter can't write NaN / pandas timestamps directly: convert
        data = []
        for row in df.itertuples(index=False):
            vals = []
            for v in row:
                if v is None or (isinstance(v, float) and np.isnan(v)) or v is pd.NaT:
                    vals.append(None)
                elif isinstance(v, pd.Timestamp):
                    vals.append(v.to_pydatetime())
                elif isinstance(v, (np.integer,)):
                    vals.append(int(v))
                elif isinstance(v, (np.floating,)):
                    vals.append(float(v))
                else:
                    vals.append(v)
            data.append(vals)

        last_row = r0 + len(df) + (1 if total_row else 0)
        last_col = first_col + len(df.columns) - 1
        opts = {"data": data, "columns": columns, "style": "Table Style Medium 2",
                "total_row": bool(total_row)}
        if table_name:
            opts["name"] = table_name
        ws.add_table(r0, first_col, last_row, last_col, opts)

        if first_row == 0 and first_col == 0 and not title:
            ws.freeze_panes(1, 0)                       # frozen header row
        if status_col and status_col in df.columns:
            ci = first_col + list(df.columns).index(status_col)
            for status in STATUS_COLOURS:
                ws.conditional_format(r0 + 1, ci, r0 + len(df), ci,
                                      {"type": "cell", "criteria": "==",
                                       "value": f'"{status}"', "format": self.fmt[status]})
        for i, c in enumerate(df.columns):            # column widths
            if c in widths:
                w = widths[c]
            else:
                sample = df[c].astype(str).head(200)
                w = min(max(len(str(c)), int(sample.str.len().max() or 0)) + 3, 45)
                if formats.get(c) in ("money", "money_k", "money_m"):
                    w = max(w, 14)
            ws.set_column(first_col + i, first_col + i, w)
        return ws, (r0, first_col, last_row, last_col)
