"""OPTIONAL plain-English explanation of an incident summary by an LLM.

Runs only when LLM_API_KEY and LLM_API_URL are set (an OpenAI-compatible chat-completions
endpoint; LLM_MODEL picks the model).  Without them the step is skipped cleanly and the
deterministic diagnosis stands on its own.

Guardrail: the reply may only reference facts present in the diagnosis and log excerpt.
Every number, check/rule ID, error type and file name in the reply is extracted and looked
up in those facts; one unsupported token and the explanation is rejected.
"""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request

TOKEN_PATTERNS = [
    r"\b(?:AUD|TXN|CLI|PIP|FIN|CTL|REC)-\d{2}\b",          # rule / check IDs
    r"\b[A-Z][A-Za-z]+(?:Error|Exception)\b",               # error types
    r"[\w./-]+\.(?:md|csv|log|json|db|sh|yaml|xlsx)\b",     # file names
]
NUMBER = re.compile(r"(?<![\w.])-?\d[\d,]*(?:\.\d+)?")

SYSTEM = ("You explain operational incidents to an on-call engineer in plain English. Use ONLY facts in the "
          "JSON you are given. Do not invent numbers, file names, error types or rule IDs. 4-6 sentences.")


def _norm_number(s: str) -> str:
    s = s.replace(",", "")
    try:
        f = float(s)
    except ValueError:
        return s
    return str(int(f)) if f == int(f) else f"{f:.2f}".rstrip("0").rstrip(".")


def unsupported_tokens(text: str, facts: str) -> list[str]:
    """Tokens in `text` that do not appear in `facts` (numbers compared after normalising)."""
    bad = []
    for pat in TOKEN_PATTERNS:
        for tok in set(re.findall(pat, text)):
            if tok not in facts:
                bad.append(tok)
    fact_numbers = {_norm_number(n) for n in NUMBER.findall(facts)}
    for n in set(NUMBER.findall(text)):
        if _norm_number(n) not in fact_numbers:
            bad.append(n)
    return sorted(set(bad))


def _post(url: str, key: str, model: str, facts: str, timeout: float = 30) -> str:
    body = json.dumps({"model": model, "temperature": 0, "max_tokens": 400,
                       "messages": [{"role": "system", "content": SYSTEM},
                                    {"role": "user", "content": facts}]}).encode()
    req = urllib.request.Request(url, data=body, method="POST",
                                 headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 — URL comes from operator config
        data = json.loads(resp.read().decode())
    return data["choices"][0]["message"]["content"].strip()


def explain(facts: dict, call=None) -> dict:
    """Return {executed, validated, text, reason, unsupported}. `call` is injectable for tests."""
    key, url = os.getenv("LLM_API_KEY", "").strip(), os.getenv("LLM_API_URL", "").strip()
    model = os.getenv("LLM_MODEL", "").strip() or "default"
    if call is None:
        if not key:
            return {"executed": False, "validated": False, "text": "", "reason": "LLM_API_KEY not set - skipped"}
        if not url:
            return {"executed": False, "validated": False, "text": "", "reason": "LLM_API_URL not set - skipped"}
        call = lambda f: _post(url, key, model, f)  # noqa: E731
    facts_text = json.dumps(facts, indent=1, default=str)
    try:
        text = call(facts_text)
    except (urllib.error.URLError, TimeoutError, KeyError, ValueError, OSError) as exc:
        return {"executed": True, "validated": False, "text": "", "reason": f"LLM call failed: {type(exc).__name__}"}
    bad = unsupported_tokens(text, facts_text)
    if bad:
        return {"executed": True, "validated": False, "text": "", "unsupported": bad,
                "reason": "rejected: reply referenced facts not in the logs/diagnosis"}
    return {"executed": True, "validated": True, "text": text, "reason": "validated against diagnosis facts"}
