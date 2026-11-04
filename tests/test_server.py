"""Exercise the MCP layer itself: tool registration, annotations and a tool call."""

import asyncio
import json

from payments_ops_mcp.server import mcp

EXPECTED_TOOLS = {
    "reconcile_payments",
    "explain_reconciliation_break",
    "list_open_disputes",
    "triage_dispute",
    "draft_evidence_pack",
    "check_refund_policy",
}


def test_tools_registered_and_read_only():
    tools = asyncio.run(mcp.list_tools())
    assert {t.name for t in tools} == EXPECTED_TOOLS
    for t in tools:
        assert t.annotations is not None and t.annotations.read_only_hint is True, t.name


def _payload(result):
    if isinstance(result, tuple):  # SDK 1.x returns (content, structured)
        content, structured = result
        return structured if structured else json.loads(content[0].text)
    if getattr(result, "structured_content", None):
        return result.structured_content
    return json.loads(result.content[0].text)


def test_call_reconcile_tool():
    result = asyncio.run(mcp.call_tool("reconcile_payments", {"date_from": "2026-10-01", "date_to": "2026-10-03"}))
    payload = _payload(result)
    assert payload["summary"]["breaks"] == 7


def test_call_refund_tool_converts_major_units():
    result = asyncio.run(mcp.call_tool("check_refund_policy", {"order_id": "ORD-1004", "amount": 10.0, "reason": "damaged", "as_of": "2026-10-10"}))
    payload = _payload(result)
    assert payload["requested"] == "USD 10.00"
    assert payload["executes_refund"] is False
