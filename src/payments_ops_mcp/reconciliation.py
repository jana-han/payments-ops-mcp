"""Three-way reconciliation: internal ledger <-> PSP transactions <-> bank deposits.

Level 1 matches each ledger order to its PSP capture (existence, amount, fee).
Level 2 matches each PSP payout batch to the bank deposit that should settle it.
Everything is read-only: the functions report breaks, they never change data.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
from typing import Any

from .data import Dataset, money

BREAK_GUIDE: dict[str, dict[str, Any]] = {
    "missing_at_psp": {
        "label": "Captured in the ledger, missing at the PSP",
        "likely_causes": ["Capture request failed or timed out after the order was marked paid", "Order captured on a different PSP account or merchant ID", "Ledger marked the order paid before the PSP confirmed"],
        "next_steps": ["Search the PSP dashboard by order ID and customer email", "Check the capture webhook and retry logs for this order", "If no money was taken, fix the order status and decide whether to re-bill or write off"],
    },
    "missing_in_ledger": {
        "label": "Money at the PSP with no matching order",
        "likely_causes": ["Order created outside the main checkout (manual or phone order)", "Ledger write failed after a successful capture", "Test or misrouted transaction on the live account"],
        "next_steps": ["Find the customer and product from the PSP record", "Create or link the missing order so revenue is recognised", "If it is not yours, refund it and raise it with the PSP"],
    },
    "amount_mismatch": {
        "label": "PSP captured a different amount than the ledger",
        "likely_causes": ["Discount, tax or shipping applied after capture", "Partial capture", "Currency conversion or rounding issue"],
        "next_steps": ["Compare the order breakdown with the PSP capture", "Correct whichever side is wrong", "If the customer was overcharged, refund the difference"],
    },
    "duplicate_capture": {
        "label": "Same order captured more than once",
        "likely_causes": ["Retry without an idempotency key", "Customer double-submitted checkout", "Webhook replay triggered a second capture"],
        "next_steps": ["Refund the extra capture before the customer disputes it", "Check whether a duplicate-processing dispute is already open", "Add idempotency keys to capture requests"],
    },
    "fee_mismatch": {
        "label": "PSP fee differs from the contracted rate",
        "likely_causes": ["Card type priced differently (e.g. international or commercial card)", "Pricing change not reflected in the contract", "PSP billing error"],
        "next_steps": ["Check the card type and the pricing schedule", "Total the overcharge across the month before raising it", "Raise a fee query with the PSP account manager"],
    },
    "settlement_mismatch": {
        "label": "Bank deposit differs from the PSP payout",
        "likely_causes": ["Reserve or rolling hold withheld from the payout", "Chargeback or refund netted from the payout", "Bank or FX fees deducted in transit"],
        "next_steps": ["Download the PSP payout report for the batch", "Look for reserves, chargebacks or adjustments", "If nothing explains it, open a ticket with the PSP and the bank"],
    },
    "missing_settlement": {
        "label": "PSP payout not received at the bank",
        "likely_causes": ["Payout still in transit or delayed by a bank holiday", "Payout paused (KYC review, risk hold)", "Paid to an old or wrong bank account"],
        "next_steps": ["Check the payout status and destination account at the PSP", "Confirm expected arrival date with the PSP", "Escalate if it is more than 2 business days late"],
    },
}


def _in_range(date: str, date_from: str | None, date_to: str | None) -> bool:
    d = date[:10]
    return (date_from is None or d >= date_from) and (date_to is None or d <= date_to)


def _expected_fee(gross: int, terms: dict[str, Any]) -> int:
    return round(gross * terms["card_fee_percent"] / 100) + terms["card_fee_fixed_minor"]


def reconcile(ds: Dataset, date_from: str | None = None, date_to: str | None = None, as_of: str | None = None) -> dict[str, Any]:
    """Run ledger<->PSP and PSP<->bank reconciliation for orders created in the date range (inclusive).

    Fees are checked against the contract version in force on each capture date.
    A payout with no bank deposit counts as in transit until its contracted payout
    delay has passed (measured from as_of, default today), and as missing after.
    """
    today = date.fromisoformat(as_of) if as_of else date.today()
    warnings: list[str] = []
    if not ds.contracts:
        warnings.append("No contract terms loaded, so fee checks were skipped. Upload your PSP pricing schedule to enable them.")
    if ds.missing:
        warnings.append(f"Not imported yet: {', '.join(ds.missing)}. Results only cover the data that is loaded.")
    currency = ds.policy.get("currency", "USD")
    tolerance = ds.policy.get("fee_tolerance_minor", 1)
    orders = [o for o in ds.orders if o["status"] == "captured" and _in_range(o["created_at"], date_from, date_to)]
    psp = [t for t in ds.psp_transactions if t["type"] == "capture" and _in_range(t["captured_at"], date_from, date_to)]

    psp_by_order: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for t in psp:
        psp_by_order[t["order_id"]].append(t)
    order_ids = {o["order_id"] for o in orders}

    breaks: list[dict[str, Any]] = []
    matched = 0
    matched_value = 0

    def add(kind: str, ref: str, amount: int, detail: str, **extra: Any) -> None:
        breaks.append({"break_id": f"BRK-{kind}-{ref}", "type": kind, "label": BREAK_GUIDE[kind]["label"], "reference": ref, "amount_minor": amount, "amount": money(amount, currency), "detail": detail, **extra})

    for o in orders:
        caps = psp_by_order.get(o["order_id"], [])
        if not caps:
            add("missing_at_psp", o["order_id"], o["amount_minor"], f"{o['order_id']} is captured in the ledger for {money(o['amount_minor'], currency)} but has no PSP capture.")
            continue
        if len(caps) > 1:
            extra = sum(c["gross_minor"] for c in caps[1:])
            add("duplicate_capture", o["order_id"], extra, f"{o['order_id']} was captured {len(caps)} times ({', '.join(c['psp_ref'] for c in caps)}). Extra money taken: {money(extra, currency)}.", psp_refs=[c["psp_ref"] for c in caps])
        cap = caps[0]
        clean = len(caps) == 1
        if cap["gross_minor"] != o["amount_minor"]:
            diff = cap["gross_minor"] - o["amount_minor"]
            add("amount_mismatch", o["order_id"], diff, f"Ledger {money(o['amount_minor'], currency)} vs PSP {money(cap['gross_minor'], currency)} ({cap['psp_ref']}); difference {money(diff, currency)}.", psp_ref=cap["psp_ref"])
            clean = False
        for c in caps:
            terms = ds.terms_on(c["captured_at"])
            if terms is None:
                continue
            expected = _expected_fee(c["gross_minor"], terms)
            if abs(c["fee_minor"] - expected) > tolerance:
                over = c["fee_minor"] - expected
                add(
                    "fee_mismatch", c["psp_ref"], over,
                    f"{c['psp_ref']} ({o['order_id']}) fee {money(c['fee_minor'], currency)} vs contracted {money(expected, currency)} "
                    f"({terms['card_fee_percent']:g}% + {money(terms['card_fee_fixed_minor'], currency)}, contract {terms['version_id']}); overcharge {money(over, currency)}.",
                    order_id=o["order_id"], contract_version=terms["version_id"],
                )
                clean = False
        if clean:
            matched += 1
            matched_value += o["amount_minor"]

    for t in psp:
        if t["order_id"] not in order_ids and not any(o["order_id"] == t["order_id"] for o in ds.orders):
            add("missing_in_ledger", t["psp_ref"], t["gross_minor"], f"{t['psp_ref']} captured {money(t['gross_minor'], currency)} for {t['order_id']}, which is not in the ledger.", order_id=t["order_id"])

    # Level 2: PSP payout batches vs bank deposits
    batches: dict[str, int] = defaultdict(int)
    batch_day: dict[str, str] = {}
    for t in psp:
        batches[t["payout_batch_id"]] += t["net_minor"]
        batch_day[t["payout_batch_id"]] = max(batch_day.get(t["payout_batch_id"], ""), t["captured_at"][:10])
    bank_by_batch = {b["payout_batch_id"]: b for b in ds.bank_settlements if b.get("payout_batch_id")}
    settlements = []
    for batch_id, expected in sorted(batches.items()):
        deposit = bank_by_batch.get(batch_id)
        if deposit is None:
            terms = ds.terms_on(batch_day[batch_id])
            delay = terms["payout_delay_days"] if terms else 2
            due = date.fromisoformat(batch_day[batch_id]) + timedelta(days=delay)
            if due >= today:
                settlements.append({"payout_batch_id": batch_id, "expected": money(expected, currency), "received": None, "status": "in_transit", "due": due.isoformat()})
                continue
            add("missing_settlement", batch_id, expected, f"PSP payout {batch_id} for {money(expected, currency)} was due by {due.isoformat()} and has no matching bank deposit.", due=due.isoformat())
            settlements.append({"payout_batch_id": batch_id, "expected": money(expected, currency), "received": None, "status": "missing", "due": due.isoformat()})
        elif deposit["amount_minor"] != expected:
            diff = deposit["amount_minor"] - expected
            add("settlement_mismatch", batch_id, diff, f"PSP payout {batch_id} expected {money(expected, currency)}, bank received {money(deposit['amount_minor'], currency)} on {deposit['value_date']} ({deposit['bank_txn_id']}); difference {money(diff, currency)}.", bank_txn_id=deposit["bank_txn_id"])
            settlements.append({"payout_batch_id": batch_id, "expected": money(expected, currency), "received": money(deposit["amount_minor"], currency), "status": "mismatch"})
        else:
            settlements.append({"payout_batch_id": batch_id, "expected": money(expected, currency), "received": money(deposit["amount_minor"], currency), "status": "matched"})

    exception_value = sum(abs(b["amount_minor"]) for b in breaks)
    return {
        "period": {"from": date_from, "to": date_to},
        "as_of": today.isoformat(),
        "data_source": ds.source,
        "warnings": warnings,
        "summary": {
            "orders_checked": len(orders),
            "orders_fully_matched": matched,
            "match_rate": f"{(matched / len(orders) * 100) if orders else 100:.1f}%",
            "matched_value": money(matched_value, currency),
            "breaks": len(breaks),
            "value_in_breaks": money(exception_value, currency),
            "breaks_by_type": {k: sum(1 for b in breaks if b["type"] == k) for k in BREAK_GUIDE if any(b["type"] == k for b in breaks)},
        },
        "settlements": settlements,
        "breaks": breaks,
    }


def explain_break(ds: Dataset, break_id: str, as_of: str | None = None) -> dict[str, Any]:
    """Return the break plus likely causes and next steps. Searches the full date range."""
    report = reconcile(ds, as_of=as_of)
    found = next((b for b in report["breaks"] if b["break_id"] == break_id), None)
    if found is None:
        raise ValueError(f"No break with id {break_id}. Run reconcile first to list current breaks.")
    guide = BREAK_GUIDE[found["type"]]
    related = []
    order_id = found.get("order_id") or (found["reference"] if found["reference"].startswith("ORD-") else None)
    if order_id:
        related = [d["dispute_id"] for d in ds.open_disputes_for(order_id)]
    return {**found, "likely_causes": guide["likely_causes"], "next_steps": guide["next_steps"], "related_open_disputes": related}
