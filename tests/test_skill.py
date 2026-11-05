"""Keep skills/payments-ops/SKILL.md in step with the server.

If a tool is renamed or a result field changes, the skill would quietly teach
agents something false. These tests fail instead.
"""

import asyncio
import re
from pathlib import Path

from payments_ops_mcp import contracts, data, disputes, imports, reconciliation, refunds
from payments_ops_mcp.server import mcp

ROOT = Path(__file__).resolve().parent.parent
SKILL = (ROOT / "skills" / "payments-ops" / "SKILL.md").read_text()
EXAMPLES = ROOT / "examples" / "onboarding"
TOOL_PREFIXES = ("reconcile_", "explain_", "list_", "triage_", "draft_", "check_", "propose_", "save_", "preview_", "import_", "onboard_", "daily_")


def _backticked() -> set[str]:
    """Code spans in the skill; `executes_refund: false` also counts as `executes_refund`."""
    spans = set(re.findall(r"`([^`\n]+)`", SKILL))
    return spans | {s.split(":")[0].strip() for s in spans if ":" in s}


def _registered() -> tuple[set[str], set[str]]:
    tools = {t.name for t in asyncio.run(mcp.list_tools())}
    prompts = {p.name for p in asyncio.run(mcp.list_prompts())}
    return tools, prompts


def test_frontmatter():
    head = SKILL.split("---")[1]
    assert re.search(r"^name: payments-ops$", head, re.M)
    description = re.search(r"^description: (.+)$", head, re.M).group(1)
    assert 50 < len(description) <= 1024


def test_every_tool_named_in_the_skill_exists():
    tools, prompts = _registered()
    named = {t for t in _backticked() if t.startswith(TOOL_PREFIXES) and re.fullmatch(r"[a-z_]+", t)}
    assert named, "expected the skill to name tools"
    assert named <= tools | prompts, f"unknown tools in SKILL.md: {sorted(named - tools - prompts)}"


def test_every_tool_is_covered_by_the_skill():
    tools, _ = _registered()
    assert tools <= _backticked(), f"tools missing from SKILL.md: {sorted(tools - _backticked())}"


def _keys(obj, out):
    if isinstance(obj, dict):
        for k, v in obj.items():
            out.add(k)
            if isinstance(v, str):
                out.add(v)
            _keys(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _keys(v, out)
    return out


def test_result_fields_the_skill_relies_on_exist():
    ds = data.load(data.SAMPLE_DIR)
    seen: set[str] = set()
    report = reconciliation.reconcile(ds, as_of="2026-10-03")
    _keys(report, seen)
    _keys(reconciliation.reconcile(ds, as_of="2026-11-05"), seen)
    _keys(reconciliation.explain_break(ds, "BRK-duplicate_capture-ORD-1020", "2026-11-05"), seen)
    _keys(disputes.list_disputes(ds, as_of="2026-11-05"), seen)
    _keys(disputes.triage(ds, "DSP-201", "2026-11-05"), seen)
    _keys(refunds.check_refund(ds, "ORD-1004", 1000, "damaged", "2026-10-10"), seen)
    _keys(imports.data_sources(), seen)
    _keys(imports.preview("psp_transactions", str(EXAMPLES / "stripe_style_balance_report.csv")), seen)
    _keys(contracts.propose({"psp_name": "X", "effective_from": "2026-01-01", "card_fee_percent": 2.9, "card_fee_fixed": 0.3,
                             "payout_delay_days": 1}, {}, None), seen)
    for status in ("verified", "quote_not_found", "number_not_in_quote", "no_source", "auto_approve", "needs_human_review", "reject"):
        seen.add(status)  # decision and check values, asserted directly in other test files

    relied_on = {
        "executes_refund", "requires_human_decision", "warnings", "mode", "sample", "in_transit", "urgent", "overdue",
        "related_open_disputes", "missing_evidence", "unmapped_required_fields", "mapping", "normalised_sample",
        "type_values_seen", "changes_vs_current", "proposal_id",
    }
    break_types = {t for t in _backticked() if t in reconciliation.BREAK_GUIDE}
    assert break_types == set(reconciliation.BREAK_GUIDE), "the skill's break table should list every break type"
    assert relied_on <= _backticked(), sorted(relied_on - _backticked())
    assert relied_on <= seen, f"fields the skill mentions but tools never return: {sorted(relied_on - seen)}"


def test_import_targets_and_parameters_match():
    for target in imports.TARGETS:
        assert f"`{target}`" in SKILL
    for param in ("as_of", "sources", "document_text", "file_path", "content", "amount_unit", "date_format", "effective_from"):
        assert f"`{param}`" in SKILL, param
