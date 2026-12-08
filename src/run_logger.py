"""
run_logger.py — governance plumbing: logging + a permanent record of every run.

  output/run.log          every log line from every run (console shows the same)
  output/run_history.csv  one row per run: when, what period, row counts, checks
                          passed/warned/failed, runtime, git commit of the code used
With the git hash you can always answer "which version of the code produced the
numbers leadership saw on 30 November?".
"""
from __future__ import annotations

import csv
import logging
import subprocess
import sys
from pathlib import Path

from src.config import PROJECT_ROOT

LOG_FORMAT = "%(asctime)s | %(levelname)-7s | %(name)-18s | %(message)s"

HISTORY_FIELDS = ["run_id", "run_started", "period", "as_of", "status", "validation_status",
                  "checks_pass", "checks_warn", "checks_fail", "raw_transactions", "clean_transactions",
                  "rows_quarantined", "reconciliation_breaks", "kpis", "commentary_source",
                  "runtime_seconds", "git_commit", "output_dir"]


def setup_logging(output_root: Path, level: int = logging.INFO) -> None:
    """Log to the console AND output/run.log (appending, UTF-8)."""
    output_root.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(level)
    for h in list(root.handlers):          # avoid duplicate lines if called twice
        root.removeHandler(h)
    fmt = logging.Formatter(LOG_FORMAT, "%Y-%m-%d %H:%M:%S")
    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(fmt)
    file_h = logging.FileHandler(output_root / "run.log", encoding="utf-8")
    file_h.setFormatter(fmt)
    root.addHandler(console)
    root.addHandler(file_h)
    for noisy in ("kaleido", "choreographer", "httpx", "httpcore", "anthropic", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def git_commit_hash() -> str:
    """Short hash of the code version; '-dirty' if there are uncommitted changes."""
    try:
        h = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=PROJECT_ROOT,
                           capture_output=True, text=True, timeout=10).stdout.strip()
        dirty = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=PROJECT_ROOT,
                               capture_output=True, text=True, timeout=10).stdout.strip()
        return (h + ("-dirty" if dirty else "")) if h else "no-git"
    except (OSError, subprocess.SubprocessError):
        return "no-git"


def append_run_history(output_root: Path, record: dict) -> Path:
    path = output_root / "run_history.csv"
    new = not path.exists()
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=HISTORY_FIELDS, extrasaction="ignore")
        if new:
            w.writeheader()
        w.writerow(record)
    return path
