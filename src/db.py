"""
db.py — one place that creates the database connection.

Default: a local SQLite file (data/payments.db) — nothing to install.
Optional: set DB_URL in .env (e.g. mysql+pymysql://user:pw@host/db) to use MySQL.
Because every module asks THIS function for an engine, switching databases is a
one-line config change, and the same /sql files run on both (we only use ANSI SQL +
window functions, which SQLite 3.25+ and MySQL 8+ both support).
"""
from __future__ import annotations

from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine

from src.config import load_config, path_from_config


def get_engine(cfg: dict | None = None, sqlite_path: str | Path | None = None) -> Engine:
    """Return a SQLAlchemy engine for MySQL (if DB_URL is set) or SQLite (default)."""
    cfg = cfg or load_config()
    db_url = cfg["env"]["db_url"]
    if db_url:
        return create_engine(db_url, future=True)

    path = Path(sqlite_path) if sqlite_path else path_from_config(cfg, "sqlite_db")
    path.parent.mkdir(parents=True, exist_ok=True)
    # as_posix() gives forward slashes, which SQLAlchemy URLs expect even on Windows.
    return create_engine(f"sqlite:///{path.as_posix()}", future=True)


def describe_engine(engine: Engine) -> str:
    """Human-readable description for logs (never prints passwords)."""
    return f"{engine.dialect.name} ({engine.url.render_as_string(hide_password=True)})"
