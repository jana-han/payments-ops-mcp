"""Refund policy checks.

check_refund answers "may we refund this, and who must approve it?". It never
moves money: the result is a proposal for a person or a downstream system with
its own controls.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from .data import Dataset, money


def check_refund(ds: Dataset, order_id: str, amount_minor: int, reason: str, as_of: str | None = None) -> dict[str, Any]:
    policy = ds.policy
    currency = policy.get("currency", "USD")
    order = ds.order(order_id)
    if order is None:
        return {"order_id": order_id, "decision": "reject", "reasons": [f"Order {order_id} not found in the ledger."], "executes_refund": False}

    today = date.fromisoformat(as_of) if as_of else date.today()
    age_days = (today - date.fromisoformat(order["created_at"][:10])).days
    refundable = order["amount_minor"] - order.get("refunded_minor", 0)
    open_disputes = ds.open_disputes_for(order_id)

    blockers: list[str] = []
    review: list[str] = []

    if amount_minor <= 0:
        blockers.append("Refund amount must be positive.")
    if amount_minor > refundable:
        blockers.append(f"Requested {money(amount_minor, currency)} but only {money(refundable, currency)} is refundable (already refunded {money(order.get('refunded_minor', 0), currency)}).")
    if open_disputes and policy.get("block_refund_when_dispute_open", True):
        ids = ", ".join(d["dispute_id"] for d in open_disputes)
        blockers.append(f"Open dispute {ids} on this order. Refunding now can mean paying twice; respond to the dispute or accept it instead.")
    if not reason.strip():
        review.append("No refund reason given.")
    if age_days > policy["refund_window_days"]:
        review.append(f"Order is {age_days} days old, outside the {policy['refund_window_days']}-day refund window.")
    if amount_minor > policy["auto_approve_max_minor"]:
        review.append(f"Amount above the auto-approve limit of {money(policy['auto_approve_max_minor'], currency)}.")

    if blockers:
        decision = "reject"
    elif review:
        decision = "needs_human_review"
    else:
        decision = "auto_approve"

    return {
        "order_id": order_id,
        "requested": money(amount_minor, currency),
        "max_refundable": money(refundable, currency),
        "order_age_days": age_days,
        "decision": decision,
        "reasons": blockers + review or ["Within policy."],
        "executes_refund": False,
        "note": "This is a policy check only. No money has moved.",
    }
