"""
config.py — loads settings once and shares them with every module.

Two sources of settings:
  1. config.yaml  -> business settings (thresholds, paths, colours). Safe to commit.
  2. .env         -> secrets (API key, DB password). Never committed.

Usage:
    from src.config import load_config, PROJECT_ROOT
    cfg = load_config()
    cfg["validation"]["reconciliation_warn_pct"]   # -> 1.0
"""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

import yaml
from dotenv import load_dotenv

# The project root is the folder that contains this "src" folder.
# Using pathlib keeps paths working on Windows (backslashes) and Mac/Linux alike.
PROJECT_ROOT = Path(__file__).resolve().parent.parent


@lru_cache(maxsize=1)  # read the file only once per run
def load_config(config_path: str | Path | None = None) -> dict:
    """Read config.yaml and .env and return the settings as a dictionary."""
    load_dotenv(PROJECT_ROOT / ".env")  # puts .env values into os.environ (if file exists)

    path = Path(config_path) if config_path else PROJECT_ROOT / "config.yaml"
    with open(path, "r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f)

    # Secrets / environment-specific settings come from environment variables.
    cfg["env"] = {
        "anthropic_api_key": os.getenv("ANTHROPIC_API_KEY", "").strip(),
        "disable_llm": os.getenv("DISABLE_LLM", "0").strip() == "1",
        "db_url": os.getenv("DB_URL", "").strip(),
    }
    return cfg


def path_from_config(cfg: dict, key: str) -> Path:
    """Turn a relative path from config.yaml (e.g. 'data/payments.db') into an absolute Path."""
    return PROJECT_ROOT / cfg["paths"][key]
