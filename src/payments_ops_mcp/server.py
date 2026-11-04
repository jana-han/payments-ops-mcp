"""payments-ops-mcp: an MCP server for payment reconciliation, chargeback triage and refund policy checks.

Every tool is read-only. The server finds problems, explains them and drafts
responses; people approve anything that moves money or goes to a card network.

Run over stdio (for Claude Desktop, Claude Code and other MCP clients):
    payments-ops-mcp
"""

from __future__ import annotations

import json
from typing import Any

from mcp.types import ToolAnnotations

try:  # MCP Python SDK 2.x
    from mcp.server.mcpserver import MCPServer as _Server
except ImportError:  # MCP Python SDK 1.x
    from mcp.server.fastmcp import FastMCP as _Server  # type: ignore[no-redef]

from . import data, disputes, reconciliation, refunds

INSTRUCTIONS = """Payments operations tools for a merchant: three-way reconciliation
(ledger, PSP, bank), chargeback triage with evidence packs, and refund policy checks.
All tools are read-only and never move money or submit anything. Present money
amounts exactly as returned. When a result says requires_human_decision or
executes_refund is false, say clearly that a person must approve the next step."""

READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)

mcp = _Server("payments-ops", instructions=INSTRUCTIONS)


def _ds() -> data.Dataset:
    # Reloaded per call so edited exports are picked up without a restart.
    return data.load()


@mcp.tool(annotations=READ_ONLY)
def reconcile_payments(date_from: str | None = None, date_to: str | None = None) -> dict[str, Any]:
    """Three-way reconciliation of the order ledger, PSP captures and bank deposits.

    Args:
        date_from: First order date to include, YYYY-MM-DD (inclusive). Omit for all.
        date_to: Last order date to include, YYYY-MM-DD (inclusive). Omit for all.

    Returns a summary (match rate, value in breaks), per-payout settlement status,
    and every break with an id you can pass to explain_reconciliation_break.
    """
    return reconciliation.reconcile(_ds(), date_from, date_to)


@mcp.tool(annotations=READ_ONLY)
def explain_reconciliation_break(break_id: str) -> dict[str, Any]:
    """Explain one reconciliation break: what happened, likely causes, next steps and any related open disputes.

    Args:
        break_id: An id from reconcile_payments, e.g. BRK-duplicate_capture-ORD-1020.
    """
    return reconciliation.explain_break(_ds(), break_id)


@mcp.tool(annotations=READ_ONLY)
def list_open_disputes(as_of: str | None = None) -> list[dict[str, Any]]:
    """List chargebacks that need a response, most urgent first.

    Args:
        as_of: Date to count days left from, YYYY-MM-DD. Defaults to today.
    """
    return disputes.list_disputes(_ds(), "needs_response", as_of)


@mcp.tool(annotations=READ_ONLY)
def triage_dispute(dispute_id: str, as_of: str | None = None) -> dict[str, Any]:
    """Assess one chargeback: reason code, evidence on file, win likelihood and a fight/review/accept recommendation.

    Args:
        dispute_id: e.g. DSP-201.
        as_of: Date to count days left from, YYYY-MM-DD. Defaults to today.
    """
    return disputes.triage(_ds(), dispute_id, as_of)


@mcp.tool(annotations=READ_ONLY)
def draft_evidence_pack(dispute_id: str, as_of: str | None = None) -> str:
    """Draft a plain-text evidence pack for a chargeback, for a person to review and submit.

    Args:
        dispute_id: e.g. DSP-201.
        as_of: Date to count days left from, YYYY-MM-DD. Defaults to today.
    """
    return disputes.evidence_pack(_ds(), dispute_id, as_of)


@mcp.tool(annotations=READ_ONLY)
def check_refund_policy(order_id: str, amount: float, reason: str, as_of: str | None = None) -> dict[str, Any]:
    """Check whether a refund is allowed and who must approve it. Does NOT issue the refund.

    Args:
        order_id: e.g. ORD-1004.
        amount: Refund amount in major units, e.g. 24.99.
        reason: Why the customer wants a refund.
        as_of: Date to measure the refund window from, YYYY-MM-DD. Defaults to today.

    Returns decision = auto_approve | needs_human_review | reject, with reasons.
    """
    return refunds.check_refund(_ds(), order_id, round(amount * 100), reason, as_of)


@mcp.resource("payments://reason-codes", name="reason_codes", description="Simplified chargeback reason codes, categories and the evidence each needs.", mime_type="application/json")
def reason_codes() -> str:
    return json.dumps(_ds().reason_codes, indent=2)


@mcp.prompt(name="daily_payments_ops_review", description="Morning review: reconciliation breaks, urgent disputes and what to do first.")
def daily_payments_ops_review(as_of: str | None = None) -> str:
    when = f" as of {as_of}" if as_of else ""
    return (
        f"Run my daily payments ops review{when}. "
        "1) Call reconcile_payments and summarise the match rate and value in breaks. "
        "2) For the three largest breaks, call explain_reconciliation_break. "
        "3) Call list_open_disputes and triage every urgent one with triage_dispute. "
        "4) Finish with a short prioritised to-do list for today, flagging anything that needs my approval. "
        "Use the money amounts exactly as the tools return them."
    )


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
