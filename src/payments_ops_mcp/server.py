"""payments-ops-mcp: an MCP server for payment reconciliation, chargeback triage and refund policy checks.

No tool moves money or submits anything. Analysis tools are read-only. Setup
tools (contract terms, mapping profiles, imports) only write to the local
workspace, and contract terms are saved only after a person confirms them.

Run over stdio (for Claude Desktop, Claude Code and other MCP clients):
    payments-ops-mcp
"""

from __future__ import annotations

import functools
import json
from collections.abc import Callable
from typing import Any

from mcp.types import ToolAnnotations

try:  # MCP Python SDK 2.x
    from mcp.server.mcpserver import MCPServer as _Server
    from mcp.server.mcpserver.exceptions import ToolError
except ImportError:  # MCP Python SDK 1.x
    from mcp.server.fastmcp import FastMCP as _Server  # type: ignore[no-redef]
    from mcp.server.fastmcp.exceptions import ToolError  # type: ignore[no-redef]

from . import contracts, data, disputes, imports, reconciliation, refunds

INSTRUCTIONS = """Payments operations tools for a merchant: three-way reconciliation
(ledger, PSP, bank), chargeback triage with evidence packs, refund policy checks,
and onboarding (contract terms, data imports). No tool moves money or submits
anything. Present money amounts exactly as returned.

Setup rules:
- Contract terms: read the person's contract, call propose_contract_terms with a
  verbatim quote for every value and the document text, show the result, and call
  save_contract_terms only after the person explicitly confirms.
- Data: call preview_import first. For a new CSV layout, show the suggested mapping
  and sample rows, and save a mapping profile only after the person agrees.
- When a result says requires_human_decision or executes_refund is false, say
  clearly that a person must approve the next step."""

READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)
WORKSPACE_WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False)

mcp = _Server("payments-ops", instructions=INSTRUCTIONS)


def _tool(annotations: ToolAnnotations) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Register a tool whose expected errors reach the agent with their message.

    SDK 2.x hides the text of unexpected exceptions, so errors written to tell the
    agent what to do next are re-raised as ToolError.
    """

    def register(fn: Callable[..., Any]) -> Callable[..., Any]:
        @functools.wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            try:
                return fn(*args, **kwargs)
            except (ValueError, PermissionError) as exc:
                raise ToolError(str(exc)) from exc

        return mcp.tool(annotations=annotations)(wrapper)

    return register


def _ds() -> data.Dataset:
    # Reloaded per call so edited exports are picked up without a restart.
    return data.load()


@_tool(READ_ONLY)
def reconcile_payments(date_from: str | None = None, date_to: str | None = None, as_of: str | None = None) -> dict[str, Any]:
    """Three-way reconciliation of the order ledger, PSP captures and bank deposits.

    Fees are checked against the contract version in force on each transaction date.
    Payouts not yet due under the contract's payout delay show as in_transit, not missing.

    Args:
        date_from: First order date to include, YYYY-MM-DD (inclusive). Omit for all.
        date_to: Last order date to include, YYYY-MM-DD (inclusive). Omit for all.
        as_of: Date to judge payout lateness from, YYYY-MM-DD. Defaults to today.

    Returns a summary (match rate, value in breaks), warnings about missing data,
    per-payout settlement status, and every break with an id for explain_reconciliation_break.
    """
    return reconciliation.reconcile(_ds(), date_from, date_to, as_of)


@_tool(READ_ONLY)
def explain_reconciliation_break(break_id: str, as_of: str | None = None) -> dict[str, Any]:
    """Explain one reconciliation break: what happened, likely causes, next steps and any related open disputes.

    Args:
        break_id: An id from reconcile_payments, e.g. BRK-duplicate_capture-ORD-1020.
        as_of: Same as_of used for reconcile_payments, if any.
    """
    return reconciliation.explain_break(_ds(), break_id, as_of)


@_tool(READ_ONLY)
def list_open_disputes(as_of: str | None = None) -> list[dict[str, Any]]:
    """List chargebacks that need a response, most urgent first.

    Args:
        as_of: Date to count days left from, YYYY-MM-DD. Defaults to today.
    """
    return disputes.list_disputes(_ds(), "needs_response", as_of)


@_tool(READ_ONLY)
def triage_dispute(dispute_id: str, as_of: str | None = None) -> dict[str, Any]:
    """Assess one chargeback: reason code, evidence on file, win likelihood and a fight/review/accept recommendation.

    Args:
        dispute_id: e.g. DSP-201.
        as_of: Date to count days left from, YYYY-MM-DD. Defaults to today.
    """
    return disputes.triage(_ds(), dispute_id, as_of)


@_tool(READ_ONLY)
def draft_evidence_pack(dispute_id: str, as_of: str | None = None) -> str:
    """Draft a plain-text evidence pack for a chargeback, for a person to review and submit.

    Args:
        dispute_id: e.g. DSP-201.
        as_of: Date to count days left from, YYYY-MM-DD. Defaults to today.
    """
    return disputes.evidence_pack(_ds(), dispute_id, as_of)


@_tool(READ_ONLY)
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


# ---------- onboarding: data sources ----------

@_tool(READ_ONLY)
def list_data_sources() -> dict[str, Any]:
    """Show what data is loaded: sample or workspace mode, row counts, date ranges, contract versions,
    mapping profiles and which files are not imported yet. Call this first when setting up."""
    return imports.data_sources()


# ---------- onboarding: contract terms ----------

@_tool(WORKSPACE_WRITE)
def propose_contract_terms(
    psp_name: str,
    effective_from: str,
    card_fee_percent: float,
    card_fee_fixed: float,
    payout_delay_days: int,
    currency: str = "USD",
    international_surcharge_percent: float | None = None,
    chargeback_fee: float | None = None,
    reserve_percent: float | None = None,
    sources: dict[str, str] | None = None,
    document_text: str | None = None,
) -> dict[str, Any]:
    """Validate contract terms extracted from a PSP contract or pricing schedule and stage them for confirmation.

    Nothing is saved yet. Call save_contract_terms after the person confirms.

    Args:
        psp_name: Payment provider name, e.g. "AcmePay".
        effective_from: Date the terms start, YYYY-MM-DD.
        card_fee_percent: Percentage fee as a percent, e.g. 2.9 for 2.9% (not 0.029).
        card_fee_fixed: Fixed fee per transaction in major units, e.g. 0.30.
        payout_delay_days: Days from capture to payout (e.g. 2 for T+2).
        currency: ISO currency code of the fees.
        international_surcharge_percent: Extra percent for international cards, if any.
        chargeback_fee: Fee per chargeback in major units, if any.
        reserve_percent: Rolling reserve percent, if any.
        sources: For each field above, the exact clause text it came from, copied verbatim.
        document_text: Full text of the contract, so each quote can be checked.

    Returns each term with a source check (verified / quote_not_found / number_not_in_quote / no_source),
    errors that block saving, warnings, changes versus the terms currently on file, and a proposal_id.
    """
    terms = {
        "psp_name": psp_name, "effective_from": effective_from, "currency": currency,
        "card_fee_percent": card_fee_percent, "card_fee_fixed": card_fee_fixed, "payout_delay_days": payout_delay_days,
        "international_surcharge_percent": international_surcharge_percent, "chargeback_fee": chargeback_fee,
        "reserve_percent": reserve_percent,
    }
    return contracts.propose({k: v for k, v in terms.items() if v is not None}, sources, document_text)


@_tool(WORKSPACE_WRITE)
def save_contract_terms(proposal_id: str, confirmed: bool) -> dict[str, Any]:
    """Save proposed contract terms as a new version. Only call after the person has explicitly confirmed them.

    Args:
        proposal_id: The id returned by propose_contract_terms.
        confirmed: Must be true, meaning the person reviewed and approved the terms.
    """
    return contracts.save(proposal_id, confirmed)


@_tool(READ_ONLY)
def list_contract_versions() -> list[dict[str, Any]]:
    """List the contract term versions on file with their effective dates."""
    return contracts.list_versions()


# ---------- onboarding: imports ----------

@_tool(READ_ONLY)
def preview_import(target: str, file_path: str | None = None, content: str | None = None, profile_name: str | None = None) -> dict[str, Any]:
    """Look at an export before importing it: detects CSV or CAMT.053, suggests a column mapping
    (or uses a matching saved profile), and shows normalised sample rows and errors.

    Args:
        target: One of orders, psp_transactions, bank_settlements, disputes.
        file_path: Path to the file on this computer. Use this or content.
        content: The file's text, if it was shared in the conversation instead.
        profile_name: A saved mapping profile to test against the file.
    """
    return imports.preview(target, file_path, content, profile_name)


@_tool(WORKSPACE_WRITE)
def save_mapping_profile(
    name: str,
    target: str,
    columns: dict[str, str],
    amount_unit: str = "major",
    defaults: dict[str, str] | None = None,
    value_maps: dict[str, dict[str, str]] | None = None,
    date_format: str | None = None,
    batch_ref_pattern: str | None = None,
) -> dict[str, Any]:
    """Save how a CSV layout maps to our fields, so the same export imports with no mapping step next time.
    Only call after the person agrees with the mapping shown by preview_import.

    Args:
        name: Profile name, e.g. "stripe-balance-report".
        target: One of orders, psp_transactions, bank_settlements, disputes.
        columns: Our field -> their column header, e.g. {"psp_ref": "balance_transaction_id"}.
        amount_unit: "major" if amounts look like 24.99, "minor" if they look like 2499.
        defaults: Values for fields the file lacks, e.g. {"currency": "USD"}.
        value_maps: Value translations per field, e.g. {"type": {"charge": "capture"}}.
        date_format: strptime format if dates are not ISO, e.g. "%d/%m/%Y".
        batch_ref_pattern: Regex to find the payout id in bank references, e.g. "PO-[0-9]+".
    """
    return imports.save_profile(name, target, columns, amount_unit, defaults, value_maps, date_format, batch_ref_pattern)


@_tool(WORKSPACE_WRITE)
def import_transactions(
    target: str,
    profile_name: str | None = None,
    file_path: str | None = None,
    content: str | None = None,
    mode: str = "append",
    batch_ref_pattern: str | None = None,
) -> dict[str, Any]:
    """Import an export into the workspace. CSV needs a saved mapping profile; CAMT.053 bank statements need none.
    Rows already imported (same id) are skipped, so re-importing a file is safe.

    Args:
        target: One of orders, psp_transactions, bank_settlements, disputes.
        profile_name: Saved mapping profile (CSV only).
        file_path: Path to the file on this computer. Use this or content.
        content: The file's text, if it was shared in the conversation instead.
        mode: "append" (default) adds new rows; "replace" swaps out everything for this target.
        batch_ref_pattern: For CAMT.053, regex to find the payout id in references.
    """
    return imports.import_file(target, file_path, content, profile_name, mode, batch_ref_pattern)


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


@mcp.prompt(name="onboard_my_payments_data", description="Guided setup: contract terms from your PSP contract, then your exports.")
def onboard_my_payments_data() -> str:
    return (
        "Help me set up payments-ops with my own data. "
        "1) Call list_data_sources to see what is loaded. "
        "2) Ask me for my PSP contract or pricing schedule. Extract the fee terms, call propose_contract_terms with a verbatim "
        "quote per value and the document text, show me the terms with their source checks, and save only after I confirm. "
        "3) For each export I give you (orders, PSP transactions, bank statement, disputes), call preview_import, show me the "
        "mapping and sample rows, save the mapping profile once I agree, then import. "
        "4) Finish with list_data_sources and a first reconcile_payments run."
    )


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
