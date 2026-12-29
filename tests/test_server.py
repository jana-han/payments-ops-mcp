"""Exercise the MCP layer itself: tool registration, annotations and tool calls."""

import asyncio
import json
from pathlib import Path

import pytest

from payments_ops_mcp.server import ToolError, mcp

READ_ONLY_TOOLS = {
    "reconcile_payments",
    "explain_reconciliation_break",
    "list_open_disputes",
    "triage_dispute",
    "draft_evidence_pack",
    "check_refund_policy",
    "list_data_sources",
    "list_contract_versions",
    "preview_import",
}
WORKSPACE_TOOLS = {"propose_contract_terms", "save_contract_terms", "save_mapping_profile", "import_transactions"}
CONTRACT = (Path(__file__).resolve().parent.parent / "examples" / "onboarding" / "acmepay_pricing_schedule.md").read_text()


def _payload(result):
    if isinstance(result, tuple):  # SDK 1.x returns (content, structured)
        content, structured = result
        structured = structured.get("result", structured) if isinstance(structured, dict) else structured
        return structured if structured else json.loads(content[0].text)
    if getattr(result, "structured_content", None):
        sc = result.structured_content
        return sc.get("result", sc) if isinstance(sc, dict) and set(sc) == {"result"} else sc
    return json.loads(result.content[0].text)


def call(name, args):
    return _payload(asyncio.run(mcp.call_tool(name, args)))


def test_tool_annotations():
    tools = {t.name: t for t in asyncio.run(mcp.list_tools())}
    assert set(tools) == READ_ONLY_TOOLS | WORKSPACE_TOOLS
    for name in READ_ONLY_TOOLS:
        assert tools[name].annotations.read_only_hint is True, name
    for name in WORKSPACE_TOOLS:
        assert tools[name].annotations.read_only_hint is False, name
        assert tools[name].annotations.destructive_hint is False, name


def test_call_reconcile_tool():
    payload = call("reconcile_payments", {"date_from": "2026-10-01", "date_to": "2026-10-03", "as_of": "2026-11-05"})
    assert payload["summary"]["breaks"] == 7


def test_call_refund_tool_converts_major_units():
    payload = call("check_refund_policy", {"order_id": "ORD-1004", "amount": 10.0, "reason": "damaged", "as_of": "2026-10-10"})
    assert payload["requested"] == "USD 10.00"
    assert payload["executes_refund"] is False


def test_contract_flow_through_mcp():
    proposal = call("propose_contract_terms", {
        "psp_name": "AcmePay", "effective_from": "2026-01-01", "card_fee_percent": 2.9, "card_fee_fixed": 0.30,
        "payout_delay_days": 1, "sources": {"card_fee_percent": "2.9% + USD 0.30 per successful card transaction"},
        "document_text": CONTRACT,
    })
    assert proposal["can_save"]
    saved = call("save_contract_terms", {"proposal_id": proposal["proposal_id"], "confirmed": True})
    assert saved["saved"] is True
    assert call("list_data_sources", {})["mode"] == "sample"  # no transactions imported yet


@pytest.mark.parametrize(
    ("name", "args", "message"),
    [
        ("explain_reconciliation_break", {"break_id": "nope"}, "Run reconcile first"),
        ("triage_dispute", {"dispute_id": "nope"}, "No dispute with id nope"),
    ],
)
def test_expected_errors_reach_the_agent(name, args, message):
    with pytest.raises(ToolError, match=message):
        call(name, args)
