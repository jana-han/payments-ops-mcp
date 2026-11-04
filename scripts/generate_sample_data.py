"""Generate the deterministic sample dataset shipped with payments-ops-mcp.

The data is fictional. It models one merchant on a single PSP (card payments,
USD, amounts in minor units) over three days, with a handful of planted
problems so the reconciliation and dispute tools have something to find:

  ORD-1007      captured in the ledger, never reached the PSP      -> missing_at_psp
  ORD-1012      PSP captured a different amount than the ledger    -> amount_mismatch
  ORD-9999      PSP transaction with no order in the ledger        -> missing_in_ledger
  ORD-1020      captured twice at the PSP                          -> duplicate_capture
  ORD-1025      PSP fee above the contracted rate                  -> fee_mismatch
  PO-20261002   bank deposit short of the PSP payout               -> settlement_mismatch
  PO-20261003   PSP payout never arrived at the bank               -> missing_settlement

Run:  python scripts/generate_sample_data.py
"""

from __future__ import annotations

import json
import random
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "src" / "payments_ops_mcp" / "sample_data"
FEE_PCT = 0.029
FEE_FIXED = 30  # minor units
DAYS = ["2026-10-01", "2026-10-02", "2026-10-03"]
SETTLE_DAY = {"2026-10-01": "2026-10-02", "2026-10-02": "2026-10-03", "2026-10-03": "2026-10-04"}


def contract_fee(amount: int) -> int:
    return round(amount * FEE_PCT) + FEE_FIXED


def main() -> None:
    rng = random.Random(42)
    orders, psp = [], []

    for i in range(36):
        n = 1000 + i + 1
        day = DAYS[i // 12]
        amount = rng.choice([1999, 2499, 3450, 4999, 5499, 7900, 8999, 12900, 15900, 24900])
        three_ds = rng.random() < 0.6
        orders.append(
            {
                "order_id": f"ORD-{n}",
                "created_at": f"{day}T{9 + (i % 12):02d}:{rng.randint(0, 59):02d}:00Z",
                "amount_minor": amount,
                "currency": "USD",
                "status": "captured",
                "customer_id": f"CUS-{rng.randint(100, 140)}",
                "evidence": {
                    "three_ds_authenticated": three_ds,
                    "avs_match": rng.random() < 0.85,
                    "cvv_match": True,
                    "delivery": {"status": "delivered", "tracking_id": f"TRK{rng.randint(100000, 999999)}", "proof_of_delivery": rng.random() < 0.7},
                    "customer_contacted": rng.random() < 0.4,
                    "prior_undisputed_orders": rng.randint(0, 6),
                },
                "refunded_minor": 0,
            }
        )

    by_id = {o["order_id"]: o for o in orders}

    # Shape the orders that the planted disputes depend on.
    by_id["ORD-1003"]["evidence"].update({"delivery": {"status": "delivered", "tracking_id": "TRK483920", "proof_of_delivery": True}, "customer_contacted": True})
    by_id["ORD-1009"]["evidence"].update({"three_ds_authenticated": True, "avs_match": True, "prior_undisputed_orders": 4})
    by_id["ORD-1015"]["evidence"].update({"customer_contacted": False, "delivery": {"status": "delivered", "tracking_id": "TRK118204", "proof_of_delivery": False}})
    by_id["ORD-1030"]["refunded_minor"] = by_id["ORD-1030"]["amount_minor"]
    by_id["ORD-1030"]["refund_issued_at"] = "2026-10-06T10:12:00Z"
    by_id["ORD-1033"]["evidence"].update({"customer_contacted": True, "delivery": {"status": "delivered", "tracking_id": "TRK771045", "proof_of_delivery": False}})

    tx = 5000
    for o in orders:
        day = o["created_at"][:10]
        if o["order_id"] == "ORD-1007":
            continue  # never reached the PSP
        captures = 2 if o["order_id"] == "ORD-1020" else 1
        for _ in range(captures):
            tx += 1
            gross = 4999 if o["order_id"] == "ORD-1012" else o["amount_minor"]
            fee = round(gross * 0.035) + FEE_FIXED if o["order_id"] == "ORD-1025" else contract_fee(gross)
            psp.append(
                {
                    "psp_ref": f"TX-{tx}",
                    "order_id": o["order_id"],
                    "type": "capture",
                    "captured_at": o["created_at"],
                    "gross_minor": gross,
                    "fee_minor": fee,
                    "net_minor": gross - fee,
                    "currency": "USD",
                    "payout_batch_id": "PO-" + day.replace("-", ""),
                }
            )

    tx += 1
    psp.append(
        {
            "psp_ref": f"TX-{tx}",
            "order_id": "ORD-9999",
            "type": "capture",
            "captured_at": "2026-10-02T16:41:00Z",
            "gross_minor": 6500,
            "fee_minor": contract_fee(6500),
            "net_minor": 6500 - contract_fee(6500),
            "currency": "USD",
            "payout_batch_id": "PO-20261002",
        }
    )

    bank = []
    for day in DAYS[:2]:
        batch = "PO-" + day.replace("-", "")
        net = sum(t["net_minor"] for t in psp if t["payout_batch_id"] == batch)
        if batch == "PO-20261002":
            net -= 1250  # deposit short of the payout
        bank.append(
            {
                "bank_txn_id": f"BNK-{batch[3:]}",
                "value_date": SETTLE_DAY[day],
                "amount_minor": net,
                "currency": "USD",
                "reference": f"ACMEPAY PAYOUT {batch}",
                "payout_batch_id": batch,
            }
        )
    # PO-20261003 never arrives.

    disputes = [
        {"dispute_id": "DSP-201", "order_id": "ORD-1003", "network": "visa", "reason_code": "13.1", "amount_minor": by_id["ORD-1003"]["amount_minor"], "opened_at": "2026-10-20", "respond_by": "2026-11-12", "status": "needs_response"},
        {"dispute_id": "DSP-202", "order_id": "ORD-1009", "network": "mastercard", "reason_code": "4837", "amount_minor": by_id["ORD-1009"]["amount_minor"], "opened_at": "2026-10-22", "respond_by": "2026-11-14", "status": "needs_response"},
        {"dispute_id": "DSP-203", "order_id": "ORD-1015", "network": "visa", "reason_code": "13.3", "amount_minor": by_id["ORD-1015"]["amount_minor"], "opened_at": "2026-10-24", "respond_by": "2026-11-16", "status": "needs_response"},
        {"dispute_id": "DSP-204", "order_id": "ORD-1020", "network": "visa", "reason_code": "12.6.1", "amount_minor": by_id["ORD-1020"]["amount_minor"], "opened_at": "2026-10-25", "respond_by": "2026-11-17", "status": "needs_response"},
        {"dispute_id": "DSP-205", "order_id": "ORD-1030", "network": "visa", "reason_code": "13.6", "amount_minor": by_id["ORD-1030"]["amount_minor"], "opened_at": "2026-10-27", "respond_by": "2026-11-19", "status": "needs_response"},
        {"dispute_id": "DSP-206", "order_id": "ORD-1033", "network": "mastercard", "reason_code": "4853", "amount_minor": by_id["ORD-1033"]["amount_minor"], "opened_at": "2026-10-14", "respond_by": "2026-11-07", "status": "needs_response"},
    ]

    policy = {
        "refund_window_days": 30,
        "auto_approve_max_minor": 10000,
        "block_refund_when_dispute_open": True,
        "fee_tolerance_minor": 1,
        "currency": "USD",
    }

    contracts = [
        {
            "version_id": "acmepay-2026-01-01",
            "psp_name": "AcmePay",
            "effective_from": "2026-01-01",
            "currency": "USD",
            "card_fee_percent": FEE_PCT * 100,
            "card_fee_fixed_minor": FEE_FIXED,
            "international_surcharge_percent": 1.0,
            "chargeback_fee_minor": 1500,
            "payout_delay_days": 1,
            "reserve_percent": 0.0,
            "sources": {"card_fee_percent": "2.9% + USD 0.30 per successful card transaction"},
            "confirmed_at": "2026-01-01T00:00:00Z",
        }
    ]

    OUT.mkdir(parents=True, exist_ok=True)
    for name, data in {
        "orders.json": orders,
        "psp_transactions.json": psp,
        "bank_settlements.json": bank,
        "disputes.json": disputes,
        "policy.json": policy,
        "contracts.json": contracts,
    }.items():
        (OUT / name).write_text(json.dumps(data, indent=2) + "\n")
    print(f"Wrote sample data to {OUT}")


if __name__ == "__main__":
    main()
