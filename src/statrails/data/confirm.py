"""Confirmations: which dataset registrations a person has signed off.

`<datasets file stem>.confirmations.json` sits beside the datasets file:
    {"<id>": {"recipe_hash": "sha256:...", "by": "name", "at": "2026-12-10T..."}}

A dataset is `confirmed` iff its stored recipe_hash equals the current one;
otherwise it is `draft`, and a stored entry with another hash means it
"changed since confirmed".
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path


def confirmations_path(datasets_path: Path) -> Path:
    datasets_path = Path(datasets_path)
    return datasets_path.with_name(f"{datasets_path.stem}.confirmations.json")


def load(path: Path) -> dict[str, dict]:
    path = Path(path)
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def save(path: Path, confirmations: dict[str, dict]) -> None:
    text = json.dumps(dict(sorted(confirmations.items())), indent=2, ensure_ascii=False) + "\n"
    Path(path).write_text(text, encoding="utf-8", newline="\n")


def status(confirmations: dict[str, dict], ds_id: str, recipe_hash: str) -> str:
    entry = confirmations.get(ds_id) or {}
    return "confirmed" if entry.get("recipe_hash") == recipe_hash else "draft"


def changed_since_confirmed(confirmations: dict[str, dict], ds_id: str, recipe_hash: str) -> bool:
    entry = confirmations.get(ds_id) or {}
    return bool(entry.get("recipe_hash")) and entry["recipe_hash"] != recipe_hash


def confirm(path: Path, ds_id: str, recipe_hash: str, by: str) -> dict:
    confirmations = load(path)
    confirmations[ds_id] = {"recipe_hash": recipe_hash, "by": by,
                            "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    save(path, confirmations)
    return confirmations[ds_id]
