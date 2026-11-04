"""Import the exports a finance team already has: CSV files and CAMT.053 bank statements.

Every PSP, bank and shop exports a different layout, so CSV imports go through a
mapping profile ("their column -> our field"). The first time, preview_import
suggests a mapping; the person confirms it once with save_mapping_profile; after
that, daily files import with no mapping step. CAMT.053 is an ISO 20022
standard, so bank statements in that format need no mapping at all.
"""

from __future__ import annotations

import csv
import io
import json
import re
import xml.etree.ElementTree as ET
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from . import data

# target -> {field: (required, aliases)}. Aliases are lower-cased, punctuation-insensitive.
TARGETS: dict[str, dict[str, tuple[bool, list[str]]]] = {
    "orders": {
        "order_id": (True, ["order_id", "order_number", "order", "name", "id"]),
        "created_at": (True, ["created_at", "created", "order_date", "date", "processed_at"]),
        "amount": (True, ["amount", "total", "total_price", "order_total", "grand_total"]),
        "currency": (False, ["currency", "currency_code"]),
        "status": (False, ["status", "financial_status", "payment_status"]),
        "customer_id": (False, ["customer_id", "customer", "customer_email", "email"]),
        "refunded": (False, ["refunded", "refunded_amount", "total_refunded"]),
    },
    "psp_transactions": {
        "psp_ref": (True, ["psp_ref", "balance_transaction_id", "transaction_id", "psp_reference", "id"]),
        "order_id": (True, ["order_id", "payment_metadata_order_id", "metadata_order_id", "merchant_reference", "reference"]),
        "captured_at": (True, ["captured_at", "created_utc", "created", "date", "booking_date"]),
        "gross": (True, ["gross", "amount", "gross_amount"]),
        "fee": (True, ["fee", "fees", "commission", "processing_fee"]),
        "net": (False, ["net", "net_amount"]),
        "currency": (False, ["currency"]),
        "type": (False, ["type", "reporting_category", "category", "record_type"]),
        "payout_batch_id": (True, ["payout_batch_id", "automatic_payout_id", "payout_id", "payout", "batch_id", "settlement_batch"]),
    },
    "bank_settlements": {
        "bank_txn_id": (True, ["bank_txn_id", "transaction_id", "reference_number", "id"]),
        "value_date": (True, ["value_date", "date", "booking_date"]),
        "amount": (True, ["amount", "credit", "credit_amount"]),
        "currency": (False, ["currency"]),
        "reference": (True, ["reference", "description", "narrative", "details"]),
        "payout_batch_id": (False, ["payout_batch_id", "payout_id", "batch_id"]),
    },
    "disputes": {
        "dispute_id": (True, ["dispute_id", "id", "case_id"]),
        "order_id": (True, ["order_id", "merchant_reference", "payment_metadata_order_id"]),
        "network": (True, ["network", "card_brand", "scheme", "brand"]),
        "reason_code": (True, ["reason_code", "reason", "network_reason_code"]),
        "amount": (True, ["amount", "disputed_amount"]),
        "opened_at": (True, ["opened_at", "created", "created_utc", "dispute_date"]),
        "respond_by": (True, ["respond_by", "evidence_due_by", "due_by", "deadline"]),
        "status": (False, ["status"]),
    },
}
ID_FIELD = {"orders": "order_id", "psp_transactions": "psp_ref", "bank_settlements": "bank_txn_id", "disputes": "dispute_id"}
AMOUNT_FIELDS = {"amount", "gross", "fee", "net", "refunded"}
DATE_ONLY = {"value_date", "opened_at", "respond_by"}
DEFAULT_BATCH_PATTERN = r"PO-[0-9A-Za-z]+"
# Common words in exports, translated after any profile value_maps.
ORDER_STATUS = {"paid": "captured", "succeeded": "captured", "completed": "captured", "complete": "captured", "settled": "captured",
                "captured": "captured", "refunded": "captured", "partially_refunded": "captured", "partially refunded": "captured",
                "authorized": "authorized", "authorised": "authorized", "pending": "authorized",
                "voided": "cancelled", "cancelled": "cancelled", "canceled": "cancelled", "failed": "failed"}
PSP_TYPE = {"charge": "capture", "payment": "capture", "capture": "capture", "sale": "capture", "settled": "capture"}
PROFILES = "mapping_profiles"


class ImportProblem(ValueError):
    pass


# ---------- reading ----------

def _read_input(file_path: str | None, content: str | None) -> str:
    if content:
        return content
    if not file_path:
        raise ImportProblem("Provide either file_path or content.")
    path = Path(file_path).expanduser()
    if not path.is_file():
        raise ImportProblem(f"File not found: {path}")
    return path.read_text(encoding="utf-8-sig")


def detect_format(text: str) -> str:
    head = text.lstrip()[:2000]
    if head.startswith("<") and "BkToCstmrStmt" in text[:20000]:
        return "camt053"
    return "csv"


def _rows(text: str) -> tuple[list[str], list[dict[str, str]]]:
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO(text), dialect=dialect)
    rows = [r for r in reader if any((v or "").strip() for v in r.values())]
    return list(reader.fieldnames or []), rows


def _key(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")


def suggest_mapping(target: str, headers: list[str]) -> dict[str, str]:
    by_key = {_key(h): h for h in headers}
    mapping: dict[str, str] = {}
    used: set[str] = set()
    for field, (_, aliases) in TARGETS[target].items():
        for alias in aliases:
            col = by_key.get(_key(alias))
            if col and col not in used:
                mapping[field] = col
                used.add(col)
                break
    return mapping


# ---------- value parsing ----------

def _amount(raw: str, unit: str) -> int:
    s = (raw or "").strip()
    negative = s.startswith("(") and s.endswith(")")
    s = re.sub(r"[^\d.\-]", "", s)
    if not s:
        raise ImportProblem(f"empty amount {raw!r}")
    try:
        value = Decimal(s)
    except InvalidOperation:
        raise ImportProblem(f"not a number: {raw!r}") from None
    if negative:
        value = -value
    return int((value * 100).quantize(Decimal("1"))) if unit == "major" else int(value)


def _datetime(raw: str, fmt: str | None) -> datetime:
    s = (raw or "").strip()
    if fmt:
        return datetime.strptime(s, fmt)
    s = s.replace(" UTC", "").replace("Z", "")
    for candidate in (s, s.replace(" ", "T")):
        try:
            return datetime.fromisoformat(candidate)
        except ValueError:
            pass
    for f in ("%d/%m/%Y", "%d/%m/%Y %H:%M", "%m/%d/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(s, f)
        except ValueError:
            pass
    raise ImportProblem(f"unrecognised date {raw!r}; set date_format in the profile")


def _normalise(target: str, row: dict[str, str], profile: dict[str, Any]) -> dict[str, Any] | None:
    cols = profile["columns"]
    unit = profile.get("amount_unit", "major")
    defaults = profile.get("defaults", {})
    value_maps = profile.get("value_maps", {})
    fmt = profile.get("date_format")

    def get(field: str) -> str | None:
        col = cols.get(field)
        v = row.get(col) if col else None
        v = v.strip() if isinstance(v, str) else v
        if v and field in value_maps:
            v = value_maps[field].get(v, value_maps[field].get(v.lower(), v))
        return v if v not in (None, "") else defaults.get(field)

    if target == "psp_transactions":
        kind = get("type") or "capture"
        kind = PSP_TYPE.get(kind.lower(), kind.lower())
        if kind != "capture":
            return None  # payouts, fees, refunds etc. are not captures
    out: dict[str, Any] = {}
    for field, (required, _) in TARGETS[target].items():
        if field == "type":
            continue
        v = get(field)
        if v is None:
            if required and not (target == "psp_transactions" and field == "net"):
                raise ImportProblem(f"missing {field}")
            continue
        if field in AMOUNT_FIELDS:
            out[f"{field}_minor"] = _amount(str(v), unit)
        elif field in ("created_at", "captured_at"):
            out[field] = _datetime(str(v), fmt).strftime("%Y-%m-%dT%H:%M:%SZ")
        elif field in DATE_ONLY:
            out[field] = _datetime(str(v), fmt).date().isoformat()
        else:
            out[field] = str(v)

    currency = out.get("currency") or defaults.get("currency") or "USD"
    out["currency"] = currency.upper()
    if target == "orders":
        out["amount_minor"] = out.pop("amount_minor")
        status = out.get("status", "captured")
        out["status"] = ORDER_STATUS.get(status.lower(), status.lower())
        out["refunded_minor"] = out.pop("refunded_minor", 0)
        out.setdefault("evidence", {})
    elif target == "psp_transactions":
        out["type"] = "capture"
        if "net_minor" not in out:
            out["net_minor"] = out["gross_minor"] - out["fee_minor"]
    elif target == "bank_settlements":
        if not out.get("payout_batch_id"):
            m = re.search(profile.get("batch_ref_pattern") or DEFAULT_BATCH_PATTERN, out.get("reference", ""))
            out["payout_batch_id"] = m.group(0) if m else None
    elif target == "disputes":
        out["network"] = out["network"].lower()
        out["status"] = out.get("status", "needs_response")
    return out


def _parse_camt053(text: str, batch_pattern: str | None) -> list[dict[str, Any]]:
    """Credit entries from an ISO 20022 camt.053 statement (any version)."""
    try:
        root = ET.fromstring(text)
    except ET.ParseError as e:
        raise ImportProblem(f"Not valid XML: {e}") from None

    def local(el: ET.Element) -> str:
        return el.tag.rsplit("}", 1)[-1]

    def find(el: ET.Element, *path: str) -> ET.Element | None:
        cur: ET.Element | None = el
        for name in path:
            cur = next((c for c in list(cur) if local(c) == name), None) if cur is not None else None
        return cur

    out = []
    for entry in (e for e in root.iter() if local(e) == "Ntry"):
        ind = find(entry, "CdtDbtInd")
        if ind is None or (ind.text or "").strip() != "CRDT":
            continue
        amt = find(entry, "Amt")
        # Elements without children are falsy, so compare with None explicitly.
        when = find(entry, "ValDt", "Dt")
        if when is None:
            when = find(entry, "BookgDt", "Dt")
        ref_el = find(entry, "AcctSvcrRef")
        if ref_el is None:
            ref_el = find(entry, "NtryRef")
        texts = [(t.text or "").strip() for t in entry.iter() if local(t) in ("Ustrd", "AddtlNtryInf") and t.text]
        reference = " ".join(texts)
        m = re.search(batch_pattern or DEFAULT_BATCH_PATTERN, reference)
        out.append(
            {
                "bank_txn_id": (ref_el.text or "").strip() if ref_el is not None else f"CAMT-{len(out) + 1}",
                "value_date": (when.text or "").strip()[:10] if when is not None else None,
                "amount_minor": _amount(amt.text or "", "major") if amt is not None else 0,
                "currency": (amt.get("Ccy") if amt is not None else None) or "USD",
                "reference": reference,
                "payout_batch_id": m.group(0) if m else None,
            }
        )
    return out


# ---------- profiles ----------

def _profiles() -> dict[str, Any]:
    path = data.workspace_dir() / f"{PROFILES}.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def save_profile(name: str, target: str, columns: dict[str, str], amount_unit: str = "major", defaults: dict[str, Any] | None = None,
                 value_maps: dict[str, dict[str, str]] | None = None, date_format: str | None = None, batch_ref_pattern: str | None = None) -> dict[str, Any]:
    if target not in TARGETS:
        raise ImportProblem(f"target must be one of {', '.join(TARGETS)}")
    if amount_unit not in ("major", "minor"):
        raise ImportProblem("amount_unit must be 'major' (e.g. 24.99) or 'minor' (e.g. 2499)")
    unknown = sorted(set(columns) - set(TARGETS[target]))
    if unknown:
        raise ImportProblem(f"Unknown fields for {target}: {', '.join(unknown)}")
    missing = [f for f, (req, _) in TARGETS[target].items() if req and f not in columns and f not in (defaults or {})
               and not (target == "bank_settlements" and f == "payout_batch_id")]
    if missing:
        raise ImportProblem(f"Map these required fields first: {', '.join(missing)}")
    if batch_ref_pattern:
        re.compile(batch_ref_pattern)
    profiles = _profiles()
    profiles[name] = {"target": target, "columns": columns, "amount_unit": amount_unit, "defaults": defaults or {},
                      "value_maps": value_maps or {}, "date_format": date_format, "batch_ref_pattern": batch_ref_pattern}
    data.write(data.workspace_dir(), PROFILES, profiles)
    return {"saved": True, "profile": name, "target": target, "profiles_on_file": sorted(profiles)}


def _workspace_contracts() -> list[dict[str, Any]]:
    path = data.workspace_dir() / "contracts.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []


def list_profiles() -> dict[str, Any]:
    return {name: {"target": p["target"], "columns": p["columns"], "amount_unit": p["amount_unit"]} for name, p in _profiles().items()}


# ---------- preview and import ----------

def preview(target: str, file_path: str | None = None, content: str | None = None, profile_name: str | None = None) -> dict[str, Any]:
    if target not in TARGETS:
        raise ImportProblem(f"target must be one of {', '.join(TARGETS)}")
    text = _read_input(file_path, content)
    fmt = detect_format(text)
    if fmt == "camt053":
        if target != "bank_settlements":
            raise ImportProblem("CAMT.053 files are bank statements; import them as target='bank_settlements'.")
        rows = _parse_camt053(text, None)
        return {"format": "camt053", "credit_entries": len(rows), "sample": rows[:3], "needs_mapping": False,
                "unmatched_to_payout": sum(1 for r in rows if not r["payout_batch_id"]),
                "next_step": "Call import_transactions with target='bank_settlements'. No mapping profile is needed."}

    headers, rows = _rows(text)
    profiles = _profiles()
    matching = [n for n, p in profiles.items() if p["target"] == target and set(p["columns"].values()) <= set(headers)]
    profile = profiles.get(profile_name) if profile_name else (profiles[matching[0]] if matching else None)
    suggested = suggest_mapping(target, headers)
    use = profile or {"columns": suggested, "amount_unit": "major"}
    unmapped_required = [f for f, (req, _) in TARGETS[target].items() if req and f not in use["columns"]
                         and not (target == "bank_settlements" and f == "payout_batch_id")]
    sample, errors = [], []
    for i, row in enumerate(rows[:20]):
        try:
            n = _normalise(target, row, use)
            if n is not None and len(sample) < 3:
                sample.append(n)
        except ImportProblem as e:
            errors.append(f"row {i + 2}: {e}")
    types = sorted({row.get(use["columns"].get("type", ""), "") for row in rows} - {""}) if "type" in use["columns"] else []
    return {
        "format": "csv",
        "rows": len(rows),
        "headers": headers,
        "matching_saved_profiles": matching,
        "using": f"saved profile '{profile_name or matching[0]}'" if profile else "suggested mapping (not saved yet)",
        "mapping": use["columns"],
        "unmapped_required_fields": unmapped_required,
        "type_values_seen": types,
        "normalised_sample": sample,
        "errors_in_first_20_rows": errors[:5],
        "next_step": (
            "Import with import_transactions using this profile." if profile else
            "Show the person the mapping and sample. If they agree, call save_mapping_profile, then import_transactions. "
            "Check amount_unit (major = 24.99, minor = 2499) and, for PSP files, map non-capture type values (e.g. charge -> capture) with value_maps."
        ),
    }


def import_file(target: str, file_path: str | None = None, content: str | None = None, profile_name: str | None = None,
                mode: str = "append", batch_ref_pattern: str | None = None) -> dict[str, Any]:
    if target not in TARGETS:
        raise ImportProblem(f"target must be one of {', '.join(TARGETS)}")
    if mode not in ("append", "replace"):
        raise ImportProblem("mode must be 'append' or 'replace'")
    text = _read_input(file_path, content)
    fmt = detect_format(text)
    skipped: list[str] = []
    if fmt == "camt053":
        if target != "bank_settlements":
            raise ImportProblem("CAMT.053 files are bank statements; import them as target='bank_settlements'.")
        new_rows = _parse_camt053(text, batch_ref_pattern)
        read = len(new_rows)
    else:
        profiles = _profiles()
        if not profile_name or profile_name not in profiles:
            raise ImportProblem("CSV imports need a saved mapping profile. Run preview_import, confirm the mapping, then save_mapping_profile.")
        profile = profiles[profile_name]
        if profile["target"] != target:
            raise ImportProblem(f"Profile '{profile_name}' is for {profile['target']}, not {target}.")
        _, rows = _rows(text)
        read = len(rows)
        new_rows = []
        for i, row in enumerate(rows):
            try:
                n = _normalise(target, row, profile)
            except ImportProblem as e:
                skipped.append(f"row {i + 2}: {e}")
                continue
            if n is None:
                skipped.append(f"row {i + 2}: not a capture ({row.get(profile['columns'].get('type', ''), '')})")
                continue
            new_rows.append(n)

    ws = data.workspace_dir()
    path = ws / f"{target}.json"
    existing = json.loads(path.read_text(encoding="utf-8")) if (mode == "append" and path.exists()) else []
    key = ID_FIELD[target]
    seen = {r[key] for r in existing}
    added = dup = 0
    for r in new_rows:
        if r[key] in seen:
            dup += 1
            continue
        existing.append(r)
        seen.add(r[key])
        added += 1
    data.write(ws, target, existing)
    still_missing = [n for n in data.DATA_FILES if not (ws / f"{n}.json").exists()]
    return {
        "imported": added,
        "rows_read": read,
        "duplicates_skipped": dup,
        "rows_skipped": len(skipped),
        "skipped_examples": skipped[:5],
        "total_in_workspace": len(existing),
        "workspace": str(ws),
        "still_to_import": still_missing,
        "note": "Reconciliation now uses your workspace data." if not still_missing else
                "Reconciliation now uses your workspace data; files not yet imported count as empty.",
    }


def data_sources() -> dict[str, Any]:
    ds = data.load()
    def span(rows: list[dict[str, Any]], field: str) -> str | None:
        dates = sorted(r[field][:10] for r in rows if r.get(field))
        return f"{dates[0]} to {dates[-1]}" if dates else None
    return {
        "mode": ds.source,
        "folder": str(ds.directory),
        "orders": {"rows": len(ds.orders), "dates": span(ds.orders, "created_at")},
        "psp_transactions": {"rows": len(ds.psp_transactions), "dates": span(ds.psp_transactions, "captured_at")},
        "bank_settlements": {"rows": len(ds.bank_settlements), "dates": span(ds.bank_settlements, "value_date")},
        "disputes": {"rows": len(ds.disputes), "open": sum(1 for d in ds.disputes if d["status"] == "needs_response")},
        "contract_versions_in_use": [f"{c['version_id']} (from {c['effective_from']})" for c in ds.contracts],
        "contract_versions_saved_in_workspace": [f"{c['version_id']} (from {c['effective_from']})" for c in _workspace_contracts()],
        "not_imported": ds.missing,
        "mapping_profiles": sorted(_profiles()),
    }
