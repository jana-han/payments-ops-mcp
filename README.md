# payments-ops-mcp

An MCP server that lets an AI agent do a payments ops analyst's morning: reconcile the ledger against the PSP and the bank, triage chargebacks, and check refunds against policy.

Every tool is **read-only**. The agent finds problems, explains them and drafts responses. A person approves anything that moves money or goes to a card network.

## Why I built this

Most "AI for payments" demos stop at a chatbot that answers FAQs. The expensive work in payments operations is elsewhere: the payout that arrived $12.50 short, the order captured twice, the chargeback due in two days that nobody has looked at.

That work is a good fit for agents because it is rules plus judgment, spread across three systems that don't agree. It is also a bad place to let an agent act on its own. So this server is designed the way I'd ship it in production: the agent gets broad read access and no write access, and every recommendation says who has to approve it.

## What it does

| Tool | What the agent gets |
| --- | --- |
| `reconcile_payments` | Three-way reconciliation: ledger to PSP captures, then PSP payouts to bank deposits. Match rate, value in breaks, every break with an id. |
| `explain_reconciliation_break` | Likely causes and next steps for one break, plus any open dispute on the same order. |
| `list_open_disputes` | Chargebacks needing a response, most urgent first. |
| `triage_dispute` | Reason code, evidence on file, win likelihood, and a fight / review / accept recommendation. |
| `draft_evidence_pack` | A plain-text evidence pack and draft response for a person to review. |
| `check_refund_policy` | Whether a refund is allowed and who must approve it. Never issues the refund. |

Also included: a `payments://reason-codes` resource (simplified Visa and Mastercard reason codes and the evidence each needs) and a `daily_payments_ops_review` prompt that chains the tools into a morning review.

### Break types it detects

`missing_at_psp` · `missing_in_ledger` · `amount_mismatch` · `duplicate_capture` · `fee_mismatch` · `settlement_mismatch` · `missing_settlement`

## Design choices

- **Read-only by design.** All tools carry `readOnlyHint`. Refund checks return `executes_refund: false`; dispute triage returns `requires_human_decision: true`.
- **Money in minor units.** Amounts are integers internally and formatted once on the way out, so the model never does float arithmetic on money.
- **Connected findings.** A duplicate capture found in reconciliation links to the duplicate-processing chargeback on the same order. That is the kind of connection a tired analyst misses.
- **Deterministic logic, model for language.** Matching, fee checks and policy rules are plain code with tests. The model explains, prioritises and drafts.
- **Bring your own data.** Point `PAYMENTS_OPS_DATA_DIR` at a folder of JSON exports in the same shape as `src/payments_ops_mcp/sample_data/`.

## Quick start

```bash
git clone <this repo> && cd payments-ops-mcp
pip install -e ".[dev]"
pytest
```

### Use it in Claude Desktop

Add to `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "payments-ops": {
      "command": "payments-ops-mcp"
    }
  }
}
```

### Use it in Claude Code

```bash
claude mcp add payments-ops -- payments-ops-mcp
```

Then ask: *"Run my daily payments ops review as of 2026-11-05."*

## The sample data

Fictional: one merchant, one PSP, 36 card orders in USD over three days, six open chargebacks. Seven problems are planted on purpose (see `scripts/generate_sample_data.py`). A run finds all seven:

```
orders_checked: 36 · fully matched: 32 · match rate: 88.9%
BRK-missing_at_psp-ORD-1007            captured in ledger, no PSP capture
BRK-amount_mismatch-ORD-1012           ledger USD 159.00 vs PSP USD 49.99
BRK-duplicate_capture-ORD-1020         captured twice, USD 159.00 extra
BRK-fee_mismatch-TX-5025               fee above contract
BRK-missing_in_ledger-TX-5037          PSP money with no order
BRK-settlement_mismatch-PO-20261002    bank deposit USD 12.50 short
BRK-missing_settlement-PO-20261003     payout never arrived
```

See [docs/demo.md](docs/demo.md) for a full tool-by-tool run.

## Limits

- Single currency and a single PSP. Multi-currency FX and multi-acquirer routing are the obvious next steps.
- Reason codes are simplified for triage. Always check current card network rules before responding to a dispute.
- Win likelihood is a transparent heuristic, not a trained model.

## Roadmap

- CSV import for common PSP payout reports
- Multi-currency settlement with FX tolerance
- Refund-abuse signals per customer
- An eval set of tricky breaks, so changes to matching logic are measured, not guessed

## License

MIT
