"""Load and store payments data.

Two places data can live:

* The **workspace** - a writable folder for the merchant's own data. It is
  PAYMENTS_OPS_DATA_DIR if set, otherwise ~/.payments-ops-mcp. Imports and
  confirmed contract terms are written here.
* The bundled, fictional **sample** dataset, used read-only when the workspace
  holds no data yet ("demo mode").

Once the workspace holds any data file, only the workspace is used; files that
have not been imported yet count as empty rather than falling back to sample
data, so real and fictional data are never mixed.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SAMPLE_DIR = Path(__file__).resolve().parent / "sample_data"
DATA_FILES = ("orders", "psp_transactions", "bank_settlements", "disputes")
DEFAULT_POLICY: dict[str, Any] = {
    "refund_window_days": 30,
    "auto_approve_max_minor": 10000,
    "block_refund_when_dispute_open": True,
    "fee_tolerance_minor": 1,
    "currency": "USD",
}


@dataclass
class Dataset:
    orders: list[dict[str, Any]]
    psp_transactions: list[dict[str, Any]]
    bank_settlements: list[dict[str, Any]]
    disputes: list[dict[str, Any]]
    policy: dict[str, Any]
    contracts: list[dict[str, Any]]
    reason_codes: dict[str, Any]
    source: str
    directory: Path
    missing: list[str] = field(default_factory=list)

    def order(self, order_id: str) -> dict[str, Any] | None:
        return next((o for o in self.orders if o["order_id"] == order_id), None)

    def dispute(self, dispute_id: str) -> dict[str, Any] | None:
        return next((d for d in self.disputes if d["dispute_id"] == dispute_id), None)

    def open_disputes_for(self, order_id: str) -> list[dict[str, Any]]:
        return [d for d in self.disputes if d["order_id"] == order_id and d["status"] in ("needs_response", "under_review")]

    def terms_on(self, day: str) -> dict[str, Any] | None:
        """Contract terms in force on a date (YYYY-MM-DD): the latest version whose effective_from is on or before it."""
        valid = [c for c in self.contracts if c["effective_from"] <= day[:10]]
        return max(valid, key=lambda c: c["effective_from"]) if valid else None


def workspace_dir() -> Path:
    return Path(os.environ.get("PAYMENTS_OPS_DATA_DIR") or Path.home() / ".payments-ops-mcp")


def _read(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    with path.open(encoding="utf-8") as f:
        return json.load(f)


def has_data(directory: Path) -> bool:
    return any((directory / f"{name}.json").exists() for name in DATA_FILES)


def load(data_dir: str | os.PathLike[str] | None = None) -> Dataset:
    """Load the workspace, or the sample data when the workspace is empty.

    Pass data_dir to load a specific folder (tests pass SAMPLE_DIR).
    """
    directory = Path(data_dir) if data_dir else workspace_dir()
    if not has_data(directory) and data_dir is None:
        directory = SAMPLE_DIR
    source = "sample" if directory == SAMPLE_DIR else "workspace"
    missing = [n for n in DATA_FILES if not (directory / f"{n}.json").exists()]
    loaded = {n: _read(directory / f"{n}.json", []) for n in DATA_FILES}
    policy = {**DEFAULT_POLICY, **_read(directory / "policy.json", {})}
    contracts = _read(directory / "contracts.json", [])
    reason_codes = _read(directory / "reason_codes.json", None) or _read(SAMPLE_DIR / "reason_codes.json", {})
    return Dataset(**loaded, policy=policy, contracts=contracts, reason_codes=reason_codes, source=source, directory=directory, missing=missing)


def write(directory: Path, name: str, value: Any) -> Path:
    """Atomically write <name>.json in a workspace folder. Never writes to the bundled sample data."""
    if directory.resolve() == SAMPLE_DIR.resolve():
        raise PermissionError("The bundled sample data is read-only. Set PAYMENTS_OPS_DATA_DIR or use the default workspace.")
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{name}.json"
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    return path


def money(minor: int, currency: str = "USD") -> str:
    sign = "-" if minor < 0 else ""
    return f"{sign}{currency} {abs(minor) / 100:,.2f}"
