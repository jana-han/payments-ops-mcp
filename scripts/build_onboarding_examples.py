"""Turn the sample dataset into the kinds of exports a real merchant would have.

Writes to examples/onboarding/:
  orders_export.csv                shop-style orders export (non-ISO dates)
  stripe_style_balance_report.csv  modelled on Stripe's itemised balance report:
                                   charges plus payout and refund rows to skip
  disputes_export.csv              PSP disputes export
  bank_statement_camt053.xml       ISO 20022 camt.053 statement, credits + one debit

Importing these files reproduces the sample dataset's reconciliation results,
which tests/test_onboarding.py checks. Column names are modelled on common
exports; check them against your own provider's files.
"""

from __future__ import annotations

import csv
import json
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SAMPLE = ROOT / "src" / "payments_ops_mcp" / "sample_data"
OUT = ROOT / "examples" / "onboarding"


def load(name):
    return json.loads((SAMPLE / f"{name}.json").read_text())


def major(minor: int) -> str:
    return f"{minor / 100:.2f}"


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    orders, psp, bank, disputes = load("orders"), load("psp_transactions"), load("bank_settlements"), load("disputes")

    with (OUT / "orders_export.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["Name", "Created at", "Total", "Currency", "Financial Status", "Email", "Total Refunded"])
        for o in orders:
            dt = datetime.strptime(o["created_at"], "%Y-%m-%dT%H:%M:%SZ")
            w.writerow([o["order_id"], dt.strftime("%d/%m/%Y %H:%M"), major(o["amount_minor"]), o["currency"], "paid",
                        f"{o['customer_id'].lower()}@example.com", major(o["refunded_minor"])])

    with (OUT / "stripe_style_balance_report.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["balance_transaction_id", "created_utc", "available_on_utc", "currency", "gross", "fee", "net",
                    "reporting_category", "source_id", "description", "payment_metadata[order_id]", "automatic_payout_id"])
        for t in psp:
            w.writerow([t["psp_ref"], t["captured_at"].replace("T", " ").replace("Z", ""), "", "usd", major(t["gross_minor"]),
                        major(t["fee_minor"]), major(t["net_minor"]), "charge", "ch_" + t["psp_ref"][3:], f"Payment for {t['order_id']}",
                        t["order_id"], t["payout_batch_id"]])
        for batch in sorted({t["payout_batch_id"] for t in psp}):
            net = sum(t["net_minor"] for t in psp if t["payout_batch_id"] == batch)
            w.writerow([f"TX-P{batch[3:]}", batch[3:7] + "-" + batch[7:9] + "-" + batch[9:] + " 23:59:00", "", "usd", major(-net), "0.00",
                        major(-net), "payout", batch, "STRIPE PAYOUT", "", ""])
        w.writerow(["TX-R9001", "2026-10-06 10:12:00", "", "usd", "-79.00", "0.00", "-79.00", "refund", "re_9001", "Refund ORD-1030", "ORD-1030", "PO-20261006"])

    with (OUT / "disputes_export.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["dispute_id", "order_id", "card_brand", "reason_code", "amount", "created", "evidence_due_by", "status"])
        for d in disputes:
            w.writerow([d["dispute_id"], d["order_id"], d["network"].upper(), d["reason_code"], major(d["amount_minor"]),
                        d["opened_at"], d["respond_by"], d["status"]])

    entries = []
    for b in bank:
        entries.append(f"""      <Ntry>
        <Amt Ccy="{b['currency']}">{major(b['amount_minor'])}</Amt>
        <CdtDbtInd>CRDT</CdtDbtInd>
        <Sts>BOOK</Sts>
        <BookgDt><Dt>{b['value_date']}</Dt></BookgDt>
        <ValDt><Dt>{b['value_date']}</Dt></ValDt>
        <AcctSvcrRef>{b['bank_txn_id']}</AcctSvcrRef>
        <NtryDtls><TxDtls><RmtInf><Ustrd>{b['reference']}</Ustrd></RmtInf></TxDtls></NtryDtls>
      </Ntry>""")
    entries.append("""      <Ntry>
        <Amt Ccy="USD">25.00</Amt>
        <CdtDbtInd>DBIT</CdtDbtInd>
        <Sts>BOOK</Sts>
        <BookgDt><Dt>2026-10-03</Dt></BookgDt>
        <ValDt><Dt>2026-10-03</Dt></ValDt>
        <AcctSvcrRef>BNK-FEE-1003</AcctSvcrRef>
        <AddtlNtryInf>MONTHLY ACCOUNT FEE</AddtlNtryInf>
      </Ntry>""")
    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<Document xmlns="urn:iso:std:iso:20022:tech:xsd:camt.053.001.02">
  <BkToCstmrStmt>
    <GrpHdr><MsgId>STMT-20261004</MsgId><CreDtTm>2026-10-04T06:00:00</CreDtTm></GrpHdr>
    <Stmt>
      <Id>STMT-20261004-01</Id>
      <Acct><Id><IBAN>AE000000000000000000001</IBAN></Id><Ccy>USD</Ccy></Acct>
{chr(10).join(entries)}
    </Stmt>
  </BkToCstmrStmt>
</Document>
"""
    (OUT / "bank_statement_camt053.xml").write_text(xml)
    print(f"Wrote onboarding examples to {OUT}")


if __name__ == "__main__":
    main()
