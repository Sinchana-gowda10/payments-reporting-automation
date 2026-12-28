"""Audit settings: audit_rules.yaml plus environment overrides for paths and thresholds."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import yaml

from src.config import PROJECT_ROOT

SEVERITIES = ["CRITICAL", "HIGH", "MEDIUM", "LOW"]
SEVERITY_RANK = {s: i for i, s in enumerate(SEVERITIES)}          # 0 = most severe
REQUIRED_RULE_FIELDS = ("id", "description", "severity", "tolerance", "owner", "check")


class ConfigError(ValueError):
    """audit_rules.yaml is missing a field or has an invalid value."""


@dataclass(frozen=True)
class AuditPaths:
    invoice_csv: Path
    output_dir: Path
    log_dir: Path

    @property
    def db(self) -> Path:
        return self.output_dir / "disputes.db"

    @property
    def latest_run(self) -> Path:
        return self.output_dir / "latest_run.json"

    @property
    def history(self) -> Path:
        return self.output_dir / "run_history.csv"

    @property
    def runs_dir(self) -> Path:
        return self.output_dir / "runs"

    @property
    def dashboard_dir(self) -> Path:
        return self.output_dir / "dashboard"


def _abs(p: str | Path) -> Path:
    p = Path(p)
    return p if p.is_absolute() else PROJECT_ROOT / p


def load_audit_config(path: str | Path | None = None) -> dict:
    """Read and validate audit_rules.yaml (fresh each call: tests and CLI may change env)."""
    path = Path(path) if path else PROJECT_ROOT / "audit_rules.yaml"
    with open(path, encoding="utf-8") as f:
        acfg = yaml.safe_load(f)
    validate_rules(acfg)
    return acfg


def validate_rules(acfg: dict) -> None:
    queues = set(acfg["routing"]["queues"])
    seen = set()
    for i, rule in enumerate(acfg.get("rules", [])):
        missing = [k for k in REQUIRED_RULE_FIELDS if k not in rule]
        if missing:
            raise ConfigError(f"rule #{i + 1} ({rule.get('id', '?')}) missing field(s): {', '.join(missing)}")
        if rule["id"] in seen:
            raise ConfigError(f"duplicate rule id {rule['id']}")
        seen.add(rule["id"])
        if rule["severity"] not in SEVERITY_RANK:
            raise ConfigError(f"{rule['id']}: severity {rule['severity']!r} not in {SEVERITIES}")
        if rule["owner"] not in queues:
            raise ConfigError(f"{rule['id']}: owner {rule['owner']!r} not in {sorted(queues)}")
        tol = rule["tolerance"]
        if not isinstance(tol, dict) or tol.get("pct", 0) < 0 or tol.get("abs", 0) < 0:
            raise ConfigError(f"{rule['id']}: tolerance must be {{pct: >=0, abs: >=0}}")
    for sev in SEVERITIES:
        if sev not in acfg["sla_hours"]:
            raise ConfigError(f"sla_hours missing {sev}")


def audit_paths(acfg: dict) -> AuditPaths:
    p = acfg["paths"]
    return AuditPaths(
        invoice_csv=_abs(os.getenv("PAYAUDIT_INVOICE_CSV") or p["invoice_csv"]),
        output_dir=_abs(os.getenv("PAYAUDIT_OUTPUT_DIR") or p["output_dir"]),
        log_dir=_abs(os.getenv("PAYAUDIT_LOG_DIR") or p["log_dir"]),
    )


def env_float(name: str, default: float) -> float:
    raw = os.getenv(name, "").strip()
    try:
        return float(raw) if raw else float(default)
    except ValueError:
        return float(default)


def health_thresholds() -> dict:
    """Shared by scripts/healthcheck.sh (same env names and defaults) and `diagnose`."""
    return {
        "max_age_hours": env_float("HEALTH_MAX_AGE_HOURS", 26),
        "max_data_lag_days": env_float("HEALTH_MAX_DATA_LAG_DAYS", 3),
        "max_duration_seconds": env_float("HEALTH_MAX_DURATION_SECONDS", 120),
        "max_errors": env_float("HEALTH_MAX_ERRORS", 0),
    }
