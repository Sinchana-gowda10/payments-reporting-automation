"""
commentary.py — GenAI-assisted executive commentary, used RESPONSIBLY.

Controls (each one is something you can point to in an interview):
  1. DATA MINIMISATION  Only aggregated KPI JSON is sent — never client names, client IDs,
                        RM names or row-level data. assert_no_client_data() enforces this
                        and blocks the call if anything client-level slips into the payload.
  2. VERSIONED PROMPT   The prompt lives in prompts/commentary_v1.md (version in its header)
                        and the version is recorded with every output.
  3. NUMBER CHECK       Every number the AI writes is extracted and matched against the KPI
                        data. Anything not found is FLAGGED (never silently accepted).
  4. HUMAN IN THE LOOP  Every output is labelled "AI-drafted – requires analyst review".
  5. ALWAYS RUNS        No API key, an API error, or a refusal -> rule-based commentary
                        generated from the same KPIs, so the report never fails because of AI.
  6. AUDIT TRAIL        The exact payload sent and the response are saved in the run folder.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

import pandas as pd

from src.config import PROJECT_ROOT
from src.metrics import Metrics
from src.validation import ValidationOutcome

log = logging.getLogger(__name__)


# ----------------------------------------------------------------------------------
# Formatting helpers (shared with the deck/Excel so numbers look identical everywhere)
# ----------------------------------------------------------------------------------
def fmt_money(x: float | None, decimals: int = 2, signed: bool = False) -> str:
    """$11.00M / $250K / $950; signed=True adds '+' to positives (for variances)."""
    if x is None or pd.isna(x):
        return "n/a"
    sign = "-" if x < 0 else ("+" if signed and x > 0 else "")
    a = abs(x)
    if a >= 1e9:
        return f"{sign}${a / 1e9:.{decimals}f}B"
    if a >= 1e6:
        return f"{sign}${a / 1e6:.{decimals}f}M"
    if a >= 1e3:
        return f"{sign}${a / 1e3:.0f}K"
    return f"{sign}${a:,.0f}"


def fmt_pct(x: float | None, signed: bool = True, unit: str = "%") -> str:
    if x is None or pd.isna(x):
        return "n/a"
    return f"{x:+.1f}{unit}" if signed else f"{x:.1f}{unit}"


# ----------------------------------------------------------------------------------
# 1. Build the payload (aggregates only)
# ----------------------------------------------------------------------------------
def _r(x, nd=2):
    return None if x is None or (isinstance(x, float) and pd.isna(x)) else round(float(x), nd)


def build_kpi_payload(m: Metrics, v: ValidationOutcome | None = None) -> dict:
    """Aggregated, non-personal data for the LLM: KPIs, segment/product/region totals,
    headline facts and data-quality status. NO client-level fields."""
    kpis = [{"id": k["id"], "name": k["name"], "unit": k["unit"], "value": _r(k["value"]),
             "prior_period": _r(k["prior"]), "change_vs_prior": _r(k["pop_change"]),
             "last_year": _r(k["last_year"]), "change_yoy": _r(k["yoy_change"]),
             "budget": _r(k["budget"]), "vs_budget": _r(k["vs_budget"]),
             "vs_budget_pct": _r(k["vs_budget_pct"]), "change_unit": k["change_type"],
             "status": k["status"]} for k in m.kpis]

    def dim(table, key, cols):
        t = m.tables[table]
        cols = [c for c in cols if c in t.columns]
        return [{key: r[key], **{c: _r(r[c]) for c in cols}} for _, r in t.iterrows()]

    cols = ["revenue", "share_pct", "pop_pct", "yoy_pct", "yoy_change", "growth_contribution_pct",
            "budget", "vs_budget", "vs_budget_pct"]
    payload = {
        "period": {"name": m.period.name, "type": m.period.period,
                   "as_of": m.period.as_of.strftime("%Y-%m-%d"),
                   "comparison_labels": {"prior": m.period.pop_label, "year": "YoY"}},
        "kpis": kpis,
        "by_segment": dim("by_segment", "segment", cols),
        "by_product": dim("by_product", "product", cols),
        "by_region": dim("by_region", "region", ["revenue", "share_pct", "pop_pct", "yoy_pct"]),
        "pipeline_by_product": dim("pipeline_by_product", "product", ["open_value", "weighted_value"]),
        "headline_facts": {k: (_r(val) if isinstance(val, float) else val)
                           for k, val in m.facts.items()},
    }
    if v is not None:
        rec = v.reconciliation
        breaks = rec[rec["status"] != "PASS"] if not rec.empty else rec
        payload["data_quality"] = {
            "overall_status": v.overall_status,
            "checks": v.counts(),
            "rows_quarantined": int(len(v.quarantine)),
            "reconciliation_breaks": [
                {"month": r.month.strftime("%b %Y"), "segment": r.segment,
                 "variance_pct": _r(r.variance_pct), "variance": _r(r.variance, 0),
                 "status": r.status} for r in breaks.itertuples()],
        }
    return payload


CLIENT_ID_PATTERN = re.compile(r"\bC\d{5}\b")


def assert_no_client_data(payload: dict, client_names: set[str] | None = None,
                          people: set[str] | None = None) -> None:
    """Privacy guard: refuse to send anything that looks client-level or personal."""
    text = json.dumps(payload)
    if CLIENT_ID_PATTERN.search(text):
        raise ValueError("Payload contains a client_id — blocked before sending to the LLM.")
    for name in (client_names or set()) | (people or set()):
        if name and name in text:
            raise ValueError(f"Payload contains a client/person name ('{name}') — blocked.")


# ----------------------------------------------------------------------------------
# 2. Number check: every number in the AI text must exist in the KPI data
# ----------------------------------------------------------------------------------
NUM_RE = re.compile(
    r"(?<![\w.])(?P<cur>\$)?(?P<num>\d[\d,]*(?:\.\d+)?)\s?(?P<suf>%|pp|bps|[KMB]\b|million\b|billion\b|thousand\b)?",
    re.IGNORECASE)
SCALE = {"k": 1e3, "thousand": 1e3, "m": 1e6, "million": 1e6, "b": 1e9, "billion": 1e9}
# dates such as "30 Nov 2026" or "Nov 30" are labels, not KPI values -> removed before checking
DATE_RE = re.compile(r"\b\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\b"
                     r"|\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{1,2}\b(?!\s*[%,.]?\d)",
                     re.IGNORECASE)


def _payload_numbers(obj) -> list[float]:
    out = []
    if isinstance(obj, dict):
        for v in obj.values():
            out += _payload_numbers(v)
    elif isinstance(obj, list):
        for v in obj:
            out += _payload_numbers(v)
    elif isinstance(obj, (int, float)) and not isinstance(obj, bool):
        out.append(abs(float(obj)))
    return out


def extract_numbers(text: str) -> list[dict]:
    """Find numbers in text and convert to their full value ($2.5M -> 2,500,000)."""
    found = []
    text = DATE_RE.sub(" ", text)
    for mt in NUM_RE.finditer(text):
        raw_num, suf, cur = mt.group("num"), (mt.group("suf") or "").lower(), mt.group("cur")
        value = float(raw_num.replace(",", ""))
        decimals = len(raw_num.split(".")[1]) if "." in raw_num else 0
        # skip years / dates, e.g. "2026" or "Nov 2026" — not KPI values
        if not suf and not cur and decimals == 0 and 1990 <= value <= 2100:
            continue
        scale = SCALE.get(suf, 1.0)
        found.append({"text": mt.group(0).strip(), "value": value * scale,
                      "half_unit": 0.5 * 10 ** (-decimals) * scale, "is_pct": suf in ("%", "pp")})
    return found


def check_numbers(text: str, payload: dict, rel_tol_pct: float = 0.6) -> list[dict]:
    """Match every number in the text to the payload, allowing for display rounding."""
    allowed = _payload_numbers(payload)
    results = []
    for n in extract_numbers(text):
        tol = lambda ref: max(n["half_unit"], abs(ref) * rel_tol_pct / 100)
        match = next((a for a in allowed if abs(a - n["value"]) <= tol(a)), None)
        results.append({"text": n["text"], "value": n["value"], "verified": match is not None})
    return results


# ----------------------------------------------------------------------------------
# 3. Rule-based fallback (deterministic; always available)
# ----------------------------------------------------------------------------------
def rule_based_commentary(payload: dict) -> dict:
    k = {x["id"]: x for x in payload["kpis"]}
    f = payload["headline_facts"]
    pop = payload["period"]["comparison_labels"]["prior"]
    name = payload["period"]["name"]
    rev = k["REV"]
    above = (rev["vs_budget"] or 0) >= 0
    bullets = [
        f"Fee revenue of {fmt_money(rev['value'])} for {name} was "
        f"{fmt_pct(abs(rev['vs_budget_pct'] or 0), signed=False)} {'above' if above else 'below'} budget "
        f"({fmt_money(rev['vs_budget'])}), {fmt_pct(rev['change_yoy'])} YoY and {fmt_pct(rev['change_vs_prior'])} {pop}."
    ]
    if f.get("growth_driver_product"):
        bullets.append(
            f"{f['growth_driver_product']} drove {fmt_pct(f['growth_driver_contribution_pct'], signed=False)} "
            f"of YoY revenue growth ({fmt_money(f['growth_driver_yoy_change'])}, "
            f"{fmt_pct(f['growth_driver_yoy_pct'])} YoY). Action: protect capacity and pricing in this product.")
    if f.get("worst_product_vs_budget"):
        bullets.append(
            f"Largest shortfall: {f['worst_product_vs_budget']} at {fmt_money(f['worst_product_vs_budget_amt'])} "
            f"({fmt_pct(f['worst_product_vs_budget_pct'])}) vs budget; {f['worst_segment_vs_budget']} is the weakest "
            f"segment ({fmt_pct(f['worst_segment_vs_budget_pct'])}). Action: product deep-dive with segment heads.")
    exp, mar, wp = k["EXPENSE"], k["MARGIN"], k["PIPE_WEIGHTED"]
    bullets.append(
        f"Operating expense {fmt_pct(exp['vs_budget_pct'])} vs budget puts margin at "
        f"{fmt_pct(mar['value'], signed=False)} (budget {fmt_pct(mar['budget'], signed=False)}); weighted pipeline "
        f"of {fmt_money(wp['value'])} is led by {f.get('top_pipeline_product', 'n/a')} "
        f"({fmt_money(f.get('top_pipeline_product_weighted'))}).")
    dq = payload.get("data_quality", {})
    breaks = dq.get("reconciliation_breaks", [])
    if breaks:
        b = max(breaks, key=lambda r: abs(r["variance_pct"]))
        bullets.append(
            f"Data caveat ({b['status']}): {b['month']} {b['segment']} ledger revenue differs from transaction "
            f"revenue by {fmt_pct(b['variance_pct'])} ({fmt_money(b['variance'])}). "
            f"Action: confirm with Finance before figures are final.")

    subject = (f"Payments {name}: revenue {fmt_money(rev['value'])}, "
               f"{fmt_pct(rev['vs_budget_pct'])} vs budget, {fmt_pct(rev['change_yoy'])} YoY")
    body = ("Hi,\n\nHere is the Payments business summary for " + name + ".\n\n"
            + "\n".join(f"• {b}" for b in bullets)
            + "\n\nThe full Excel pack, dashboard and QBR deck are attached. "
              "Happy to walk through any of the drivers.\n\n— Business Management Reporting")
    return {"bullets": bullets, "email_subject": subject, "email_body": body}


# ----------------------------------------------------------------------------------
# 4. LLM call (Anthropic Claude)
# ----------------------------------------------------------------------------------
def load_prompt(path: Path) -> tuple[str, str, str]:
    """Return (version, system_prompt, user_template) from the versioned prompt file."""
    text = path.read_text(encoding="utf-8")
    version = re.search(r"^version:\s*(\S+)", text, re.M).group(1)
    system = text.split("## SYSTEM", 1)[1].split("## USER", 1)[0].strip()
    user = text.split("## USER", 1)[1].strip()
    return version, system, user


OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "bullets": {"type": "array", "items": {"type": "string"}},
        "email_subject": {"type": "string"},
        "email_body": {"type": "string"},
    },
    "required": ["bullets", "email_subject", "email_body"],
    "additionalProperties": False,
}


def call_llm(payload: dict, cfg: dict, system: str, user_template: str) -> dict:
    """Ask Claude for commentary. Raises on any problem so the caller can fall back."""
    import anthropic  # imported here so the tool runs even if the package is missing

    user = (user_template.replace("{period_name}", payload["period"]["name"])
                         .replace("{period_type}", payload["period"]["type"])
                         .replace("{pop_label}", payload["period"]["comparison_labels"]["prior"])
                         .replace("{kpi_json}", json.dumps(payload, indent=2)))
    client = anthropic.Anthropic(api_key=cfg["env"]["anthropic_api_key"] or None)
    # Beta endpoint only for server-side refusal fallbacks: if the model declines, the API
    # retries on a fallback model inside the same call (routing chosen by Anthropic).
    response = client.beta.messages.create(
        model=cfg["ai"]["model"],
        max_tokens=cfg["ai"]["max_tokens"],
        system=system,
        messages=[{"role": "user", "content": user}],
        output_config={"effort": "medium",
                       "format": {"type": "json_schema", "schema": OUTPUT_SCHEMA}},
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
    )
    if response.stop_reason == "refusal":
        raise RuntimeError("model declined the request (refusal)")
    if response.stop_reason == "max_tokens":
        raise RuntimeError("response truncated at max_tokens")
    text = next(b.text for b in response.content if b.type == "text")
    data = json.loads(text)
    log.info("LLM commentary received (model %s, request %s)", response.model,
             getattr(response, "_request_id", "n/a"))
    return data


# ----------------------------------------------------------------------------------
# 5. Orchestration
# ----------------------------------------------------------------------------------
@dataclass
class Commentary:
    source: str                    # "llm" or "rule-based"
    model: str | None
    prompt_version: str
    bullets: list[str]
    email_subject: str
    email_body: str
    label: str
    number_check: list[dict] = field(default_factory=list)
    note: str = ""
    generated_at: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))

    @property
    def unverified(self) -> list[dict]:
        return [n for n in self.number_check if not n["verified"]]

    @property
    def check_status(self) -> str:
        n = len(self.number_check)
        return (f"All {n} numbers verified against KPI data" if not self.unverified
                else f"{len(self.unverified)} of {n} numbers NOT found in KPI data — review flagged items")


def generate_commentary(m: Metrics, v: ValidationOutcome | None, cfg: dict, model: dict | None = None,
                        out_dir: Path | None = None) -> Commentary:
    ai = cfg["ai"]
    payload = build_kpi_payload(m, v)
    if model is not None:   # privacy guard with real client & RM names from this run
        assert_no_client_data(payload, set(model["clients"]["client_name"]),
                              set(model["clients"]["relationship_manager"]))
    version, system, user_t = load_prompt(PROJECT_ROOT / ai["prompt_file"])

    use_llm = bool(cfg["env"]["anthropic_api_key"]) and not cfg["env"]["disable_llm"]
    source, model_name, note = "rule-based", None, ""
    if use_llm:
        try:
            data = call_llm(payload, cfg, system, user_t)
            source, model_name = "llm", ai["model"]
        except Exception as exc:              # any failure -> deterministic fallback
            note = f"LLM unavailable ({type(exc).__name__}: {exc}); rule-based commentary used."
            log.warning(note)
            data = rule_based_commentary(payload)
    else:
        note = "No API key configured (or DISABLE_LLM=1); rule-based commentary used."
        log.info(note)
        data = rule_based_commentary(payload)

    c = Commentary(source=source, model=model_name,
                   prompt_version=version if source == "llm" else f"rules (prompt {version} not used)",
                   bullets=data["bullets"], email_subject=data["email_subject"],
                   email_body=data["email_body"], label=ai["review_label"], note=note)
    full_text = " ".join(c.bullets + [c.email_subject, c.email_body])
    c.number_check = check_numbers(full_text, payload, ai["number_match_tolerance_pct"])
    log.info("Commentary (%s): %s", c.source, c.check_status)

    if out_dir:
        save_commentary(c, payload, out_dir)
    return c


def save_commentary(c: Commentary, payload: dict, out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "ai_payload_sent.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    (out_dir / "commentary.json").write_text(json.dumps(asdict(c), indent=2), encoding="utf-8")
    flagged = "\n".join(f"- ⚠ `{n['text']}` not found in KPI data" for n in c.unverified) or "- none"
    md = [f"# Executive commentary — {payload['period']['name']}",
          f"> **{c.label}**  ",
          f"> Source: {c.source}{' (' + c.model + ')' if c.model else ''} · prompt {c.prompt_version} · "
          f"generated {c.generated_at}",
          f"> Number check: {c.check_status}" + (f"  \n> Note: {c.note}" if c.note else ""),
          "", "## Key messages", *[f"- {b}" for b in c.bullets],
          "", "## Draft leadership email", f"**Subject:** {c.email_subject}", "", c.email_body,
          "", "## Number verification", flagged]
    (out_dir / "commentary.md").write_text("\n".join(md), encoding="utf-8")
