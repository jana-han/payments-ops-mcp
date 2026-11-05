"""See what the tools return without an MCP client.

    python scripts/demo.py review     # the morning reconciliation and dispute review
    python scripts/demo.py contract   # contract terms checked against the source document

Runs on the bundled sample data with a fixed date, so the output is the same
every time. The agent normally calls these same functions through MCP.
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
os.environ.setdefault("PAYMENTS_OPS_DATA_DIR", tempfile.mkdtemp())  # never touch a real workspace

from payments_ops_mcp import contracts, data, disputes, reconciliation  # noqa: E402

AS_OF = "2026-11-05"


def review() -> None:
    ds = data.load(data.SAMPLE_DIR)
    report = reconciliation.reconcile(ds, as_of=AS_OF)
    s = report["summary"]
    print(f"Reconciliation as of {AS_OF} (sample data)")
    print(f"  {s['orders_checked']} orders checked · {s['orders_fully_matched']} fully matched · match rate {s['match_rate']}")
    print(f"  {s['breaks']} breaks · {s['value_in_breaks']} in breaks\n")
    for b in report["breaks"]:
        print(f"  {b['type']:<20} {b['reference']:<13} {b['amount']:>13}")
    linked = reconciliation.explain_break(ds, "BRK-duplicate_capture-ORD-1020", AS_OF)
    print(f"\n  duplicate_capture ORD-1020 → related open dispute: {', '.join(linked['related_open_disputes'])}")
    print("\nDisputes needing a response")
    for d in disputes.list_disputes(ds, as_of=AS_OF):
        t = disputes.triage(ds, d["dispute_id"], AS_OF)
        flag = "URGENT " if d["urgent"] else ""
        print(f"  {d['dispute_id']}  {d['days_left']:>2} days  {flag:<7}{t['win_likelihood']:<6}  {t['recommendation'].split(':')[0].split(',')[0]}")
    print("\nNo tool moved money. Recommendations need a person's approval.")


def contract() -> None:
    doc = (ROOT / "examples" / "onboarding" / "acmepay_pricing_schedule.md").read_text()
    terms = dict(psp_name="AcmePay", effective_from="2026-01-01", currency="USD", card_fee_percent=2.9, card_fee_fixed=0.30,
                 chargeback_fee=10.00, payout_delay_days=1)
    sources = {
        "card_fee_percent": "Standard card transactions: 2.9% + USD 0.30 per successful card transaction.",
        "card_fee_fixed": "2.9% + USD 0.30 per successful card transaction",
        "chargeback_fee": "Chargeback fee: USD 10.00 per dispute",
        "payout_delay_days": "1 business day after capture (T+1)",
    }
    print("Contract terms read from acmepay_pricing_schedule.md")
    print("(the chargeback fee was misread as USD 10.00; the document says USD 15.00)\n")
    result = contracts.propose(terms, sources, doc)
    for t in result["terms"]:
        mark = "✓" if t["status"] == "verified" else "✗"
        print(f"  {mark} {t['label']:<36} {t['value']:<11} {t['status']}")
    print()
    for w in result["warnings"]:
        print(f"  ! {w}")
    print("\nNothing is saved until a person confirms the terms.")


if __name__ == "__main__":
    {"review": review, "contract": contract}.get(sys.argv[1] if len(sys.argv) > 1 else "", lambda: print(__doc__))()
