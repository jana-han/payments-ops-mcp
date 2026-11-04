"""Onboarding: contract terms from a document, and imports from real-world export formats."""

from pathlib import Path

import pytest

from payments_ops_mcp import contracts, data, imports, reconciliation

EXAMPLES = Path(__file__).resolve().parent.parent / "examples" / "onboarding"
CONTRACT = (EXAMPLES / "acmepay_pricing_schedule.md").read_text()
AS_OF = "2026-11-05"

V1 = dict(psp_name="AcmePay", effective_from="2026-01-01", currency="USD", card_fee_percent=2.9, card_fee_fixed=0.30,
          international_surcharge_percent=1.0, chargeback_fee=15.00, payout_delay_days=1, reserve_percent=0)
V1_SOURCES = {
    "card_fee_percent": "Standard card transactions: 2.9% + USD 0.30 per successful card transaction.",
    "card_fee_fixed": "2.9% + USD 0.30 per successful card transaction",
    "international_surcharge_percent": "an additional 1.0% applies",
    "chargeback_fee": "Chargeback fee: USD 15.00 per dispute",
    "payout_delay_days": "1 business day after capture (T+1)",
    "reserve_percent": "Rolling reserve: 0% of settlement value.",
}


def _save(terms, sources):
    proposal = contracts.propose(terms, sources, CONTRACT)
    assert proposal["can_save"], proposal["errors"]
    return contracts.save(proposal["proposal_id"], confirmed=True)


# ---------- contract terms ----------

def test_every_quoted_value_is_verified_against_the_document():
    proposal = contracts.propose(V1, V1_SOURCES, CONTRACT)
    assert proposal["errors"] == []
    assert {t["field"]: t["status"] for t in proposal["terms"]} == {f: "verified" for f in V1_SOURCES}


def test_invented_quote_is_flagged():
    sources = {**V1_SOURCES, "chargeback_fee": "Chargeback fee: USD 10.00 per dispute"}
    proposal = contracts.propose({**V1, "chargeback_fee": 10.0}, sources, CONTRACT)
    check = next(t for t in proposal["terms"] if t["field"] == "chargeback_fee")
    assert check["status"] == "quote_not_found"
    assert proposal["warnings"]


def test_real_quote_with_wrong_number_is_flagged():
    proposal = contracts.propose({**V1, "chargeback_fee": 25.0}, V1_SOURCES, CONTRACT)
    assert next(t for t in proposal["terms"] if t["field"] == "chargeback_fee")["status"] == "number_not_in_quote"


@pytest.mark.parametrize("override,message", [
    ({"card_fee_percent": 0.029}, "looks like a fraction"),
    ({"card_fee_percent": 29}, "outside the plausible range"),
    ({"payout_delay_days": 1.5}, "whole number"),
    ({"effective_from": "1 Jan 2026"}, "YYYY-MM-DD"),
])
def test_implausible_values_block_saving(override, message):
    proposal = contracts.propose({**V1, **override}, V1_SOURCES, CONTRACT)
    assert not proposal["can_save"]
    assert any(message in e for e in proposal["errors"])


def test_save_requires_confirmation():
    proposal = contracts.propose(V1, V1_SOURCES, CONTRACT)
    assert contracts.save(proposal["proposal_id"], confirmed=False)["saved"] is False
    assert contracts.save(proposal["proposal_id"], confirmed=True)["saved"] is True
    assert contracts.save(proposal["proposal_id"], confirmed=True)["saved"] is False  # one-time use


def test_amendment_creates_a_second_version(isolated_workspace):
    _save(V1, V1_SOURCES)
    v2 = {**V1, "effective_from": "2026-11-01", "card_fee_percent": 2.7}
    proposal = contracts.propose(v2, {**V1_SOURCES, "card_fee_percent": "2.7% + USD 0.30 per successful card transaction"}, CONTRACT)
    assert proposal["changes_vs_current"] == [{"term": "card_fee_percent", "from": 2.9, "to": 2.7}]
    contracts.save(proposal["proposal_id"], confirmed=True)
    ds = data.load(isolated_workspace)
    assert ds.terms_on("2026-10-15")["card_fee_percent"] == 2.9
    assert ds.terms_on("2026-11-02")["card_fee_percent"] == 2.7


# ---------- imports ----------

def _onboard_all():
    _save(V1, V1_SOURCES)
    for target, file, name in [
        ("orders", "orders_export.csv", "shop-orders"),
        ("psp_transactions", "stripe_style_balance_report.csv", "stripe-balance"),
        ("disputes", "disputes_export.csv", "psp-disputes"),
    ]:
        preview = imports.preview(target, str(EXAMPLES / file))
        assert preview["unmapped_required_fields"] == []
        fmt = "%d/%m/%Y %H:%M" if target == "orders" else None
        imports.save_profile(name, target, preview["mapping"], "major", {"currency": "USD"}, None, fmt)
        imports.import_file(target, str(EXAMPLES / file), profile_name=name)
    imports.import_file("bank_settlements", str(EXAMPLES / "bank_statement_camt053.xml"))


def test_imported_exports_reproduce_sample_reconciliation(isolated_workspace):
    _onboard_all()
    ws = data.load()
    assert ws.source == "workspace" and ws.missing == []
    imported = reconciliation.reconcile(ws, as_of=AS_OF)
    sample = reconciliation.reconcile(data.load(data.SAMPLE_DIR), as_of=AS_OF)
    assert {b["break_id"] for b in imported["breaks"]} == {b["break_id"] for b in sample["breaks"]}
    assert imported["settlements"] == sample["settlements"]
    assert imported["summary"]["match_rate"] == sample["summary"]["match_rate"]


def test_non_capture_rows_are_skipped():
    _save(V1, V1_SOURCES)
    preview = imports.preview("psp_transactions", str(EXAMPLES / "stripe_style_balance_report.csv"))
    imports.save_profile("stripe-balance", "psp_transactions", preview["mapping"])
    result = imports.import_file("psp_transactions", str(EXAMPLES / "stripe_style_balance_report.csv"), profile_name="stripe-balance")
    assert result["imported"] == 37
    assert result["rows_skipped"] == 4  # 3 payouts + 1 refund


def test_reimport_is_idempotent():
    imports.import_file("bank_settlements", str(EXAMPLES / "bank_statement_camt053.xml"))
    again = imports.import_file("bank_settlements", str(EXAMPLES / "bank_statement_camt053.xml"))
    assert again["imported"] == 0 and again["duplicates_skipped"] == 2


def test_camt053_skips_debits_and_extracts_payout_ids():
    preview = imports.preview("bank_settlements", str(EXAMPLES / "bank_statement_camt053.xml"))
    assert preview["credit_entries"] == 2
    assert preview["sample"][0]["payout_batch_id"] == "PO-20261001"


def test_csv_import_requires_saved_profile():
    with pytest.raises(imports.ImportProblem, match="mapping profile"):
        imports.import_file("orders", str(EXAMPLES / "orders_export.csv"))


def test_profile_must_map_required_fields():
    with pytest.raises(imports.ImportProblem, match="required"):
        imports.save_profile("bad", "orders", {"order_id": "Name"})


def test_partial_workspace_warns_and_does_not_mix_sample_data():
    imports.import_file("bank_settlements", str(EXAMPLES / "bank_statement_camt053.xml"))
    ws = data.load()
    assert ws.source == "workspace"
    assert ws.orders == []
    report = reconciliation.reconcile(ws, as_of=AS_OF)
    assert any("Not imported yet" in w for w in report["warnings"])
    assert any("No contract terms" in w for w in report["warnings"])


def test_content_can_be_passed_instead_of_a_path():
    text = (EXAMPLES / "disputes_export.csv").read_text()
    assert imports.preview("disputes", content=text)["rows"] == 6
