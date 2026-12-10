"""The server-facing metadata.json (docs/data-contract.md).

Ported from column_metadata in the former runtime/R/prepare_dataset.R. It
holds no row-level values: no values at all for character (ID-like or
free-text) columns, factor levels only up to MAX_LISTED_LEVELS, and a file
source as `file:<basename>` plus its sha256, never a local path.
"""

from __future__ import annotations

import math
from pathlib import Path

import polars as pl

from statrails.data.contract import CONTRACT_VERSION
from statrails.data.spec import DatasetSpec

MAX_LISTED_LEVELS = 50


def _number(v):
    """JSON-friendly min/max: whole floats as ints (as R's jsonlite wrote them)."""
    if isinstance(v, float) and v.is_integer() and abs(v) < 2**53:
        return int(v)
    return v


def column_metadata(name: str, s: pl.Series, col: dict, role: str | None, label: str | None,
                    levels_source: str | None) -> dict:
    meta = {"name": name, "type": col["type"], "role": role, "label": label, "n_missing": s.null_count()}
    if col["type"] == "factor":
        levels = col["levels"]
        # The level cap only limits what metadata lists; it never limits bindings.
        meta["n_levels"] = len(levels)
        meta["levels_source"] = levels_source
        if len(levels) <= MAX_LISTED_LEVELS:
            meta["levels"] = list(levels)
        else:
            meta["levels_truncated"] = True
    if col["type"] in ("numeric", "integer"):
        v = s.drop_nulls()
        meta["integer_valued"] = bool((v == v.round(0)).all()) if col["type"] == "numeric" else True
        # min/max of the non-missing values, for the binary and count role types.
        if v.len():
            mn, mx = v.min(), v.max()
            if all(math.isfinite(float(x)) for x in (mn, mx)):
                meta["min"], meta["max"] = _number(mn), _number(mx)
    return meta


def source_description(spec: DatasetSpec, parent_source: str | None = None) -> str:
    if spec.view_of is not None:
        return parent_source or f"view:{spec.view_of}"
    if spec.source_kind in ("file", "prep_r", "prep_py"):
        return f"file:{Path(spec.source).name}"
    return spec.source


def build_metadata(spec: DatasetSpec, df: pl.DataFrame, contract: dict, *, roles: dict[str, str],
                   labels: dict[str, str], levels_source: dict[str, str], recipe_hash: str,
                   status: str, source: str, source_sha256: str | None, prepared_with: dict) -> dict:
    role_of = {col: role for role, col in roles.items()}
    columns = [
        column_metadata(c["name"], df.get_column(c["name"]), c, role_of.get(c["name"]), labels.get(c["name"]),
                        levels_source.get(c["name"]))
        for c in contract["columns"]
    ]
    return {
        "id": spec.id,
        "description": spec.description,
        "source": source,
        "source_sha256": source_sha256,
        "view_of": spec.view_of,
        "status": status,
        "recipe_hash": recipe_hash,
        "contract_version": CONTRACT_VERSION,
        "n_rows": df.height,
        "hash": contract["hash"],
        "columns": columns,
        "prepared_with": prepared_with,
    }
