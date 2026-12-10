"""Level inference for text columns nobody declared levels for.

A text column becomes a factor when it has at most MAX_INFERRED_LEVELS
distinct values and is not ID-like (contract.is_id_like); its levels are the
distinct values in C (byte) order, marked `levels_source: inferred`. Other
text columns stay `character`, and no values of them are sent to the server.
"""

from __future__ import annotations

import polars as pl

from statrails.data.contract import is_id_like

MAX_INFERRED_LEVELS = 20


def infer_levels(df: pl.DataFrame, known: set[str]) -> dict[str, list[str]]:
    """Inferred levels for text columns not in `known` (declared or source levels)."""
    out: dict[str, list[str]] = {}
    for name, dtype in df.schema.items():
        if name in known or not (dtype == pl.String or isinstance(dtype, (pl.Categorical, pl.Enum))):
            continue
        s = df.get_column(name).cast(pl.String)
        values = s.drop_nulls().unique()
        if values.len() == 0 or values.len() > MAX_INFERRED_LEVELS or is_id_like(name, s):
            continue
        # Python str order is code-point order, which is UTF-8 byte order: R's C collation.
        out[name] = sorted(values.to_list())
    return out
