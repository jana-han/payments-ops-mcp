import pytest

from payments_ops_mcp import data, disputes, reconciliation, refunds

AS_OF = "2026-11-05"


@pytest.fixture(scope="module")
def ds():
    return data.load(data.SAMPLE_DIR)


def test_reconcile_finds_every_planted_break(ds):
    report = reconciliation.reconcile(ds)
    ids = {b["break_id"] for b in report["breaks"]}
    assert ids == {
        "BRK-missing_at_psp-ORD-1007",
        "BRK-amount_mismatch-ORD-1012",
        "BRK-duplicate_capture-ORD-1020",
        "BRK-fee_mismatch-TX-5025",
        "BRK-missing_in_ledger-TX-5037",
        "BRK-settlement_mismatch-PO-20261002",
        "BRK-missing_settlement-PO-20261003",
    }
    assert report["summary"]["orders_checked"] == 36
    assert report["summary"]["orders_fully_matched"] == 32


def test_settlement_status(ds):
    status = {s["payout_batch_id"]: s["status"] for s in reconciliation.reconcile(ds)["settlements"]}
    assert status == {"PO-20261001": "matched", "PO-20261002": "mismatch", "PO-20261003": "missing"}


def test_date_filter_limits_scope(ds):
    report = reconciliation.reconcile(ds, "2026-10-01", "2026-10-01")
    assert report["summary"]["orders_checked"] == 12
    assert {b["type"] for b in report["breaks"]} == {"missing_at_psp", "amount_mismatch"}
    assert [s["status"] for s in report["settlements"]] == ["matched"]


def test_explain_break_links_open_dispute(ds):
    explained = reconciliation.explain_break(ds, "BRK-duplicate_capture-ORD-1020")
    assert explained["related_open_disputes"] == ["DSP-204"]
    assert explained["next_steps"]


def test_explain_unknown_break(ds):
    with pytest.raises(ValueError):
        reconciliation.explain_break(ds, "BRK-nope")


def test_disputes_sorted_by_urgency(ds):
    rows = disputes.list_disputes(ds, as_of=AS_OF)
    assert rows[0]["dispute_id"] == "DSP-206"
    assert rows[0]["urgent"] is True
    assert [r["days_left"] for r in rows] == sorted(r["days_left"] for r in rows)


@pytest.mark.parametrize(
    "dispute_id,likelihood",
    [("DSP-201", "High"), ("DSP-202", "High"), ("DSP-203", "Low"), ("DSP-204", "Low"), ("DSP-205", "High"), ("DSP-206", "Medium")],
)
def test_triage_likelihood(ds, dispute_id, likelihood):
    result = disputes.triage(ds, dispute_id, AS_OF)
    assert result["win_likelihood"] == likelihood
    assert result["requires_human_decision"] is True


def test_duplicate_dispute_recommends_accept_and_refund(ds):
    assert disputes.triage(ds, "DSP-204", AS_OF)["recommendation"].startswith("Accept, and refund")


def test_evidence_pack_is_a_draft(ds):
    pack = disputes.evidence_pack(ds, "DSP-201", AS_OF)
    assert "DRAFT" in pack and "proof of delivery" in pack


def test_refund_blocked_by_open_dispute(ds):
    result = refunds.check_refund(ds, "ORD-1003", 1000, "late delivery", "2026-10-10")
    assert result["decision"] == "reject"
    assert result["executes_refund"] is False


def test_refund_auto_approve_within_policy(ds):
    assert refunds.check_refund(ds, "ORD-1004", 1000, "damaged", "2026-10-10")["decision"] == "auto_approve"


def test_refund_over_limit_needs_review(ds):
    order = next(o for o in ds.orders if o["amount_minor"] > 10000 and not ds.open_disputes_for(o["order_id"]))
    result = refunds.check_refund(ds, order["order_id"], order["amount_minor"], "changed mind", "2026-10-10")
    assert result["decision"] == "needs_human_review"


def test_refund_more_than_refundable_rejected(ds):
    result = refunds.check_refund(ds, "ORD-1030", 100, "again", "2026-10-10")
    assert result["decision"] == "reject"


def test_refund_outside_window_needs_review(ds):
    assert refunds.check_refund(ds, "ORD-1004", 1000, "late", "2026-12-31")["decision"] == "needs_human_review"


def test_empty_workspace_falls_back_to_sample():
    assert data.load().source == "sample"


def test_sample_data_is_read_only():
    with pytest.raises(PermissionError):
        data.write(data.SAMPLE_DIR, "orders", [])


def test_payout_not_yet_due_is_in_transit(ds):
    report = reconciliation.reconcile(ds, as_of="2026-10-03")
    status = {s["payout_batch_id"]: s["status"] for s in report["settlements"]}
    assert status["PO-20261003"] == "in_transit"
    assert "BRK-missing_settlement-PO-20261003" not in {b["break_id"] for b in report["breaks"]}


def test_fee_break_names_contract_version(ds):
    fee = next(b for b in reconciliation.reconcile(ds)["breaks"] if b["type"] == "fee_mismatch")
    assert fee["contract_version"] == "acmepay-2026-01-01"


def test_triage_includes_chargeback_fee(ds):
    assert "chargeback fee" in disputes.triage(ds, "DSP-201", AS_OF)["cost_if_lost"]
