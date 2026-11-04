"""Load payments data from JSON files.

By default the bundled, fictional sample dataset is used. Point the
PAYMENTS_OPS_DATA_DIR environment variable at a folder with the same five
files (orders, psp_transactions, bank_settlements, disputes, policy) to run the
tools on your own exports.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SAMPLE_DIR = Path(__file__).resolve().parent / "sample_data"
FILES = ("orders", "psp_transactions", "bank_settlements", "disputes", "policy")


@dataclass
class Dataset:
    orders: list[dict[str, Any]]
    psp_transactions: list[dict[str, Any]]
    bank_settlements: list[dict[str, Any]]
    disputes: list[dict[str, Any]]
    policy: dict[str, Any]
    reason_codes: dict[str, Any]
    source: str

    def order(self, order_id: str) -> dict[str, Any] | None:
        return next((o for o in self.orders if o["order_id"] == order_id), None)

    def dispute(self, dispute_id: str) -> dict[str, Any] | None:
        return next((d for d in self.disputes if d["dispute_id"] == dispute_id), None)

    def open_disputes_for(self, order_id: str) -> list[dict[str, Any]]:
        return [d for d in self.disputes if d["order_id"] == order_id and d["status"] in ("needs_response", "under_review")]


def _read(path: Path) -> Any:
    with path.open(encoding="utf-8") as f:
        return json.load(f)


def load(data_dir: str | os.PathLike[str] | None = None) -> Dataset:
    directory = Path(data_dir or os.environ.get("PAYMENTS_OPS_DATA_DIR") or SAMPLE_DIR)
    missing = [name for name in FILES if not (directory / f"{name}.json").exists()]
    if missing:
        raise FileNotFoundError(f"{directory} is missing: {', '.join(m + '.json' for m in missing)}")
    loaded = {name: _read(directory / f"{name}.json") for name in FILES}
    codes_path = directory / "reason_codes.json"
    reason_codes = _read(codes_path if codes_path.exists() else SAMPLE_DIR / "reason_codes.json")
    return Dataset(**loaded, reason_codes=reason_codes, source="sample" if directory == SAMPLE_DIR else str(directory))


def money(minor: int, currency: str = "USD") -> str:
    sign = "-" if minor < 0 else ""
    return f"{sign}{currency} {abs(minor) / 100:,.2f}"
