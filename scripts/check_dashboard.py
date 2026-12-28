"""Headless browser check of the ops dashboard (local file or live URL).

    python scripts/check_dashboard.py https://<user>.github.io/<repo>/ [--out result.json]

Passes when the page loads with HTTP 200 (or from file), has the expected title and KPI
tiles, and produced zero JavaScript errors (console errors + uncaught page errors).
Requires: python -m pip install playwright && python -m playwright install chromium
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright


def check(url: str, timeout_ms: int = 30_000) -> dict:
    if not url.startswith(("http://", "https://", "file://")):
        url = Path(url).resolve().as_uri()
    console_errors, page_errors = [], []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: page_errors.append(str(e)))
        response = page.goto(url, wait_until="networkidle", timeout=timeout_ms)
        status = response.status if response else None
        title = page.title()
        tiles = page.locator(".tile").count()
        charts = page.locator("figure.chart svg").count()
        last_status = page.locator(".tile .tv").first.inner_text() if tiles else ""
        if page.locator("#owner-filter option").count() > 1:      # exercise the JS filter
            page.select_option("#owner-filter", index=1)
        visible_rows = page.locator("#top-disputes tbody tr:visible").count()
        browser.close()
    ok = (status in (None, 200) and title == "Invoice Audit Ops Dashboard" and tiles >= 8
          and not console_errors and not page_errors)
    return {"url": url, "ok": ok, "http_status": status, "title": title, "tiles": tiles, "svg_charts": charts,
            "last_run_status": last_status, "rows_after_owner_filter": visible_rows,
            "console_errors": console_errors, "page_errors": page_errors,
            "js_errors": len(console_errors) + len(page_errors)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("url")
    ap.add_argument("--out")
    args = ap.parse_args()
    result = check(args.url)
    text = json.dumps(result, indent=2)
    print(text)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
