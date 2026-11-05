"""Contract terms: Claude reads the document, code checks, a person confirms, the server stores.

Flow:
1. The person shares their PSP contract or pricing schedule with the agent.
2. The agent extracts the terms and calls propose_contract_terms, quoting the
   clause each value came from and passing the document text.
3. This module validates every value, checks each quote really appears in the
   document and contains the number, and diffs against the terms in force.
4. The person reviews; save_contract_terms(proposal_id, confirmed=True) stores
   the terms as a new version with an effective date.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime, timezone
from typing import Any

from . import data
from .data import money

# field -> (label, unit, min, max, required)
FIELDS: dict[str, tuple[str, str, float, float, bool]] = {
    "card_fee_percent": ("Card fee (percentage)", "percent", 0.01, 10, True),
    "card_fee_fixed": ("Card fee (fixed per transaction)", "major", 0, 10, True),
    "international_surcharge_percent": ("International card surcharge", "percent", 0, 5, False),
    "chargeback_fee": ("Chargeback fee", "major", 0, 100, False),
    "payout_delay_days": ("Payout delay (days after capture)", "days", 0, 30, True),
    "reserve_percent": ("Rolling reserve", "percent", 0, 50, False),
}
MINOR_FIELDS = {"card_fee_fixed": "card_fee_fixed_minor", "chargeback_fee": "chargeback_fee_minor"}
PROPOSALS = "_proposals"


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace(" ", " ")).strip().lower()


def _numbers(text: str) -> list[float]:
    return [float(n.replace(",", "")) for n in re.findall(r"\d[\d,]*(?:\.\d+)?", text)]


def _check_source(field: str, value: float, quote: str | None, document: str | None) -> dict[str, str]:
    if not quote:
        return {"status": "no_source", "note": "No clause quoted. Ask the person to confirm this value."}
    if document is None:
        return {"status": "not_checked", "note": "Document text not supplied, so the quote could not be checked."}
    if _norm(quote) not in _norm(document):
        return {"status": "quote_not_found", "note": "This quote does not appear in the document. Re-read the clause."}
    numbers = _numbers(quote)
    candidates = {round(value, 4)}
    if FIELDS[field][1] == "major":
        candidates.add(round(value * 100, 4))  # "30 cents"
    if not any(round(n, 4) in candidates for n in numbers):
        return {"status": "number_not_in_quote", "note": f"The quoted clause does not contain {value:g}."}
    return {"status": "verified", "note": "Quote found in the document and contains the value."}


def _current_workspace_contracts() -> list[dict[str, Any]]:
    path = data.workspace_dir() / "contracts.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []


def _proposals() -> dict[str, Any]:
    path = data.workspace_dir() / f"{PROPOSALS}.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def propose(terms: dict[str, Any], sources: dict[str, str] | None = None, document_text: str | None = None) -> dict[str, Any]:
    """Validate extracted contract terms and stage them for confirmation. Stores nothing permanent."""
    sources = sources or {}
    errors: list[str] = []
    warnings: list[str] = []
    checks = []

    psp = str(terms.get("psp_name", "")).strip()
    if not psp:
        errors.append("psp_name is required.")
    eff = str(terms.get("effective_from", "")).strip()
    try:
        date.fromisoformat(eff)
    except ValueError:
        errors.append("effective_from must be a date in YYYY-MM-DD format.")
    currency = str(terms.get("currency", "USD")).upper()
    if not re.fullmatch(r"[A-Z]{3}", currency):
        errors.append("currency must be a 3-letter code such as USD or AED.")

    normalised: dict[str, Any] = {"psp_name": psp, "effective_from": eff, "currency": currency}
    for field, (label, unit, lo, hi, required) in FIELDS.items():
        raw = terms.get(field)
        if raw is None:
            if required:
                errors.append(f"{field} ({label}) is required.")
            continue
        try:
            value = float(raw)
        except (TypeError, ValueError):
            errors.append(f"{field} must be a number, got {raw!r}.")
            continue
        if unit == "percent" and 0 < value < 0.2 and field == "card_fee_percent":
            errors.append(f"card_fee_percent {value:g} looks like a fraction. Send it as a percentage, e.g. 2.9 for 2.9%.")
            continue
        if not lo <= value <= hi:
            errors.append(f"{field} = {value:g} is outside the plausible range {lo:g}-{hi:g}. Check the document.")
            continue
        if unit == "days" and value != int(value):
            errors.append(f"{field} must be a whole number of days.")
            continue
        if field in MINOR_FIELDS:
            normalised[MINOR_FIELDS[field]] = round(value * 100)
        elif unit == "days":
            normalised[field] = int(value)
        else:
            normalised[field] = value
        check = _check_source(field, value, sources.get(field), document_text)
        if check["status"] not in ("verified", "not_checked"):
            warnings.append(f"{label}: {check['note']}")
        days = int(value)
        display = f"{value:g}%" if unit == "percent" else money(round(value * 100), currency) if unit == "major" else f"{days} day{'' if days == 1 else 's'}"
        checks.append({"field": field, "label": label, "value": display, "source": sources.get(field), **check})

    current = None
    if not errors:
        versions = [c for c in _current_workspace_contracts() if c["effective_from"] <= eff]
        current = max(versions, key=lambda c: c["effective_from"]) if versions else None
        if current and current["effective_from"] == eff:
            warnings.append(f"A contract version already starts on {eff}; saving will replace it.")

    changes = []
    if current:
        for key in ("card_fee_percent", "card_fee_fixed_minor", "international_surcharge_percent", "chargeback_fee_minor", "payout_delay_days", "reserve_percent"):
            if current.get(key) != normalised.get(key):
                changes.append({"term": key, "from": current.get(key), "to": normalised.get(key)})

    proposal_id = "PROP-" + hashlib.sha1(json.dumps(normalised, sort_keys=True).encode()).hexdigest()[:8].upper()
    if not errors:
        staged = _proposals()
        staged[proposal_id] = {"terms": normalised, "sources": sources, "checks": checks, "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        data.write(data.workspace_dir(), PROPOSALS, staged)

    return {
        "proposal_id": proposal_id if not errors else None,
        "can_save": not errors,
        "terms": checks,
        "errors": errors,
        "warnings": warnings,
        "changes_vs_current": changes if current else "No earlier contract on file; this will be the first version.",
        "next_step": "Show these terms to the person. Only after they confirm, call save_contract_terms with this proposal_id and confirmed=true."
        if not errors else "Fix the errors and propose again.",
    }


def save(proposal_id: str, confirmed: bool) -> dict[str, Any]:
    """Store a confirmed proposal as a contract version. Requires explicit confirmation."""
    if not confirmed:
        return {"saved": False, "reason": "Not confirmed. Ask the person to review the proposed terms first."}
    staged = _proposals()
    proposal = staged.get(proposal_id)
    if proposal is None:
        return {"saved": False, "reason": f"No pending proposal {proposal_id}. Propose the terms again."}

    terms = proposal["terms"]
    version = {
        "version_id": f"{re.sub(r'[^a-z0-9]+', '-', terms['psp_name'].lower()).strip('-')}-{terms['effective_from']}",
        **terms,
        "international_surcharge_percent": terms.get("international_surcharge_percent", 0.0),
        "chargeback_fee_minor": terms.get("chargeback_fee_minor", 0),
        "reserve_percent": terms.get("reserve_percent", 0.0),
        "sources": proposal["sources"],
        "confirmed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    contracts = [c for c in _current_workspace_contracts() if c["effective_from"] != terms["effective_from"]]
    contracts.append(version)
    contracts.sort(key=lambda c: c["effective_from"])
    ws = data.workspace_dir()
    data.write(ws, "contracts", contracts)
    del staged[proposal_id]
    data.write(ws, PROPOSALS, staged)

    note = "Fee checks now use these terms for transactions on or after the effective date."
    if not data.has_data(ws):
        note = "Saved. Reconciliation still shows sample data until you import your own transactions."
    return {"saved": True, "version_id": version["version_id"], "effective_from": version["effective_from"], "versions_on_file": len(contracts), "note": note}


def list_versions() -> list[dict[str, Any]]:
    return [
        {
            "version_id": c["version_id"],
            "psp_name": c["psp_name"],
            "effective_from": c["effective_from"],
            "card_fee": f"{c['card_fee_percent']:g}% + {money(c['card_fee_fixed_minor'], c.get('currency', 'USD'))}",
            "payout_delay_days": c["payout_delay_days"],
        }
        for c in data.load().contracts
    ]
