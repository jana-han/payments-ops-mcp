"""Dispute (chargeback) triage and evidence packs.

The tools recommend; a person decides. Nothing here submits a response to a
card network or PSP.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from .data import Dataset, money

URGENT_DAYS = 3


def _days_left(respond_by: str, as_of: str | None) -> int:
    today = date.fromisoformat(as_of) if as_of else date.today()
    return (date.fromisoformat(respond_by) - today).days


def _reason(ds: Dataset, dispute: dict[str, Any]) -> tuple[str, dict[str, Any], dict[str, Any]]:
    code = ds.reason_codes["codes"].get(dispute["network"], {}).get(dispute["reason_code"])
    if code is None:
        raise ValueError(f"Unknown reason code {dispute['network']} {dispute['reason_code']}. Add it to reason_codes.json.")
    category = code["category"]
    return category, code, ds.reason_codes["categories"][category]


def list_disputes(ds: Dataset, status: str | None = "needs_response", as_of: str | None = None) -> list[dict[str, Any]]:
    rows = []
    for d in ds.disputes:
        if status and d["status"] != status:
            continue
        category, code, cat = _reason(ds, d)
        left = _days_left(d["respond_by"], as_of)
        rows.append(
            {
                "dispute_id": d["dispute_id"],
                "order_id": d["order_id"],
                "amount": money(d["amount_minor"], ds.policy.get("currency", "USD")),
                "reason": f"{d['network'].title()} {d['reason_code']} - {code['name']}",
                "category": cat["label"],
                "respond_by": d["respond_by"],
                "days_left": left,
                "urgent": 0 <= left <= URGENT_DAYS,
                "overdue": left < 0,
                "status": d["status"],
            }
        )
    return sorted(rows, key=lambda r: r["days_left"])


def _evidence_items(ds: Dataset, dispute: dict[str, Any], category: str) -> list[dict[str, Any]]:
    order = ds.order(dispute["order_id"]) or {}
    ev = order.get("evidence", {})
    delivery = ev.get("delivery", {})
    dup_caps = [t for t in ds.psp_transactions if t["order_id"] == dispute["order_id"] and t["type"] == "capture"]
    items: list[dict[str, Any]] = []

    def item(name: str, have: bool, detail: str) -> None:
        items.append({"evidence": name, "available": have, "detail": detail})

    if category == "fraud":
        item("3-D Secure authentication", bool(ev.get("three_ds_authenticated")), "Authenticated" if ev.get("three_ds_authenticated") else "Not authenticated")
        item("AVS match", bool(ev.get("avs_match")), "Match" if ev.get("avs_match") else "No match")
        item("CVV match", bool(ev.get("cvv_match")), "Match" if ev.get("cvv_match") else "No match")
        n = ev.get("prior_undisputed_orders", 0)
        item("Prior undisputed orders", n >= 2, f"{n} earlier orders from this customer")
        item("Proof of delivery", bool(delivery.get("proof_of_delivery")), delivery.get("tracking_id", "No tracking"))
    elif category == "not_received":
        item("Carrier tracking showing delivery", delivery.get("status") == "delivered", f"{delivery.get('status', 'unknown')} ({delivery.get('tracking_id', 'no tracking')})")
        item("Signed or photographed proof of delivery", bool(delivery.get("proof_of_delivery")), "On file" if delivery.get("proof_of_delivery") else "Not on file")
        item("Customer communication", bool(ev.get("customer_contacted")), "On file" if ev.get("customer_contacted") else "None on file")
    elif category == "not_as_described":
        item("Product description at time of purchase", True, "From catalog history")
        item("Return policy shown at checkout", True, "Standard policy")
        item("Customer communication and resolution offered", bool(ev.get("customer_contacted")), "On file" if ev.get("customer_contacted") else "None on file")
    elif category == "credit_not_processed":
        refunded = order.get("refunded_minor", 0)
        item("Proof refund was issued", refunded >= dispute["amount_minor"], f"{money(refunded)} refunded on {order.get('refund_issued_at', 'n/a')[:10]}" if refunded else "No refund issued")
        item("Refund policy shown at checkout", True, "Standard policy")
    elif category == "duplicate":
        item("Charges belong to separate orders", len(dup_caps) <= 1, f"{len(dup_caps)} capture(s) at the PSP for this order: {', '.join(t['psp_ref'] for t in dup_caps)}")
        item("Duplicate already refunded", order.get("refunded_minor", 0) > 0, "Refunded" if order.get("refunded_minor", 0) else "Not refunded")
    elif category == "cancelled_recurring":
        item("Cancellation policy accepted", True, "Standard terms")
        item("No cancellation request before billing", True, "Assumed; confirm in support inbox")
    return items


def triage(ds: Dataset, dispute_id: str, as_of: str | None = None) -> dict[str, Any]:
    d = ds.dispute(dispute_id)
    if d is None:
        raise ValueError(f"No dispute with id {dispute_id}.")
    category, code, cat = _reason(ds, d)
    items = _evidence_items(ds, d, category)
    have = {i["evidence"] for i in items if i["available"]}
    left = _days_left(d["respond_by"], as_of)

    if category == "fraud":
        if "3-D Secure authentication" in have:
            strength, why = "High", "3-D Secure authentication usually shifts fraud liability to the issuer."
        else:
            score = sum(x in have for x in ("AVS match", "CVV match", "Prior undisputed orders", "Proof of delivery"))
            strength, why = ("Medium", "No 3-D Secure, but several supporting signals.") if score >= 3 else ("Low", "No 3-D Secure and few supporting signals.")
    elif category == "not_received":
        if "Signed or photographed proof of delivery" in have:
            strength, why = "High", "Signed or photographed proof of delivery directly answers the claim."
        elif "Carrier tracking showing delivery" in have:
            strength, why = "Medium", "Tracking shows delivery but there is no signed proof."
        else:
            strength, why = "Low", "No delivery evidence."
    elif category == "not_as_described":
        strength, why = ("Medium", "You have a record of the customer contact to show good faith.") if "Customer communication and resolution offered" in have else ("Low", "No record of customer contact or a resolution offered.")
    elif category == "credit_not_processed":
        strength, why = ("High", "The refund was already issued; proof of it should win.") if "Proof refund was issued" in have else ("Low", "No refund on record. If one is owed, issue it.")
    elif category == "duplicate":
        strength, why = ("High", "The order has a single capture at the PSP.") if "Charges belong to separate orders" in have else ("Low", "The order really was captured twice.")
    else:
        strength, why = "Medium", "Depends on the cancellation record."

    if strength == "High":
        action = "Fight: submit the evidence pack."
    elif strength == "Medium":
        action = "Review: worth fighting if the evidence pack reads well; a person should decide."
    else:
        action = "Accept: unlikely to win. Fix the root cause."
        if category == "duplicate":
            action = "Accept, and refund the extra capture if the dispute does not already cover it. Add idempotency keys to captures."

    currency = ds.policy.get("currency", "USD")
    terms = ds.terms_on(d["opened_at"])
    cb_fee = terms.get("chargeback_fee_minor", 0) if terms else 0
    return {
        "dispute_id": dispute_id,
        "order_id": d["order_id"],
        "amount": money(d["amount_minor"], currency),
        "cost_if_lost": money(d["amount_minor"] + cb_fee, currency) + (f" (incl. {money(cb_fee, currency)} chargeback fee)" if cb_fee else ""),
        "reason": f"{d['network'].title()} {d['reason_code']} - {code['name']}",
        "category": cat["label"],
        "respond_by": d["respond_by"],
        "days_left": left,
        "urgent": 0 <= left <= URGENT_DAYS,
        "win_likelihood": strength,
        "rationale": why,
        "recommendation": action,
        "evidence": items,
        "missing_evidence": [i["evidence"] for i in items if not i["available"]],
        "network_note": cat.get("notes", ""),
        "requires_human_decision": True,
    }


def evidence_pack(ds: Dataset, dispute_id: str, as_of: str | None = None) -> str:
    """Draft a plain-text evidence pack a person can review and submit."""
    t = triage(ds, dispute_id, as_of)
    order = ds.order(t["order_id"]) or {}
    lines = [
        f"EVIDENCE PACK (DRAFT) - {t['dispute_id']}",
        f"Order {t['order_id']} | {t['amount']} | {t['reason']}",
        f"Respond by {t['respond_by']} ({t['days_left']} days left)",
        "",
        f"Recommendation: {t['recommendation']}",
        f"Win likelihood: {t['win_likelihood']} - {t['rationale']}",
        "",
        "Evidence:",
    ]
    for i in t["evidence"]:
        lines.append(f"  [{'x' if i['available'] else ' '}] {i['evidence']}: {i['detail']}")
    if t["missing_evidence"]:
        lines += ["", "Gather before submitting:"] + [f"  - {m}" for m in t["missing_evidence"]]
    lines += [
        "",
        "Draft response:",
        f"  The order {t['order_id']} was placed on {order.get('created_at', '')[:10]} for {t['amount']}. "
        + _draft_sentence(t),
        "",
        "This is a draft. Review it, attach the documents and submit through your PSP.",
    ]
    return "\n".join(lines)


def _draft_sentence(t: dict[str, Any]) -> str:
    have = [i for i in t["evidence"] if i["available"]]
    if not have:
        return "We have no evidence to contest this dispute and recommend accepting it."
    listed = "; ".join(f"{i['evidence'].lower()} ({i['detail']})" for i in have)
    return f"We contest this {t['category'].lower()} dispute. Supporting evidence: {listed}."
