"""The StatRails data contract (version 1): normalize, check and hash.

A prepared dataset is `data.parquet` holding plain values only, plus a local
`contract.json` that says what the values mean (column types, full factor
levels in order) and carries the hash v2. See docs/data-contract.md, which is
the normative text; this module implements it.

This module imports only polars and the standard library: the exported
standalone prep.py inlines it (normalize, hash_v2, is_id_like), so keep it
free of statrails imports.
"""

from __future__ import annotations

import hashlib
import json
import re
import struct
from pathlib import Path

import polars as pl

CONTRACT_VERSION = 1
HASH_PREFIX = "sha256v2:"

# Contract types and the one parquet (polars) type each is stored as.
CONTRACT_TYPES = ("character", "factor", "integer", "numeric", "logical", "date", "datetime")
INT32_MAX = 2**31 - 1  # R's NA_integer_ is -2^31, so int32 values are limited to +-(2^31 - 1)
FLOAT_EXACT_INT = 2**53
# Datetimes reach R as double seconds; microseconds survive the trip exactly
# only while |seconds| < 2^32. The contract keeps a margin: [1900, 2100).
DATETIME_MIN_US = -2208988800 * 10**6  # 1900-01-01T00:00:00Z
DATETIME_MAX_US = 4102444800 * 10**6  # 2100-01-01T00:00:00Z (exclusive)

ID_NAME_PATTERN = re.compile(r"id$|subjid|usubjid|name|email|comment|text", re.IGNORECASE)
ID_DISTINCT_RATIO = 0.5

_INT_SMALL = (pl.Int8, pl.Int16, pl.UInt8, pl.UInt16)
_INT_WIDE = (pl.Int64, pl.UInt32, pl.UInt64)


class ContractError(ValueError):
    """Data that cannot be brought under the contract. `problems` lists each
    reason, every one naming its column."""

    def __init__(self, problems: list[str]):
        self.problems = list(problems)
        super().__init__("; ".join(self.problems))


def is_id_like(name: str, s: pl.Series) -> bool:
    """ID-like: the name looks like an identifier or free text, or more than
    half of the non-missing values are distinct. ID-like columns never become
    factors, and their values are never sent to the server."""
    if ID_NAME_PATTERN.search(name):
        return True
    n = s.len() - s.null_count()
    return n > 0 and s.drop_nulls().n_unique() / n > ID_DISTINCT_RATIO


def contract_type(dtype: pl.DataType, has_levels: bool = False) -> str | None:
    """The contract type of a stored (normalized) polars dtype, or None if the
    dtype is not allowed in a contract parquet file."""
    if dtype == pl.String:
        return "factor" if has_levels else "character"
    if dtype == pl.Int32:
        return "integer"
    if dtype == pl.Float64:
        return "numeric"
    if dtype == pl.Boolean:
        return "logical"
    if dtype == pl.Date:
        return "date"
    if isinstance(dtype, pl.Datetime) and dtype.time_unit == "us" and dtype.time_zone == "UTC":
        return "datetime"
    return None


def _sample(values: list, k: int = 5) -> str:
    shown = ", ".join(repr(v) for v in values[:k])
    return shown + (f", ... ({len(values)} in all)" if len(values) > k else "")


def _apply_levels(name: str, s: pl.Series, levels: list, problems: list[str]) -> pl.Series | None:
    if not isinstance(levels, list) or not levels:
        problems.append(f"levels.{name}: must be a non-empty list")
        return None
    if any(isinstance(v, float) or v is None for v in levels):
        problems.append(f"levels.{name}: levels must be strings or integers, not decimals or nulls")
        return None
    str_levels = [str(v).lower() if isinstance(v, bool) else str(v) for v in levels]
    if len(set(str_levels)) != len(str_levels):
        problems.append(f"levels.{name}: duplicated level(s) {_sample(sorted({v for v in str_levels if str_levels.count(v) > 1}))}")
        return None
    dt = s.dtype
    if isinstance(dt, (pl.Categorical, pl.Enum)) or dt == pl.String:
        out = s.cast(pl.String)
    elif dt.is_integer():
        out = s.cast(pl.String)
    elif dt == pl.Boolean:
        out = s.cast(pl.String)  # "true" / "false"
    else:
        problems.append(f"levels.{name}: column is {dt}; levels apply to text or integer columns "
                        "(convert it with a derive step first)")
        return None
    unknown = out.drop_nulls().unique().sort().to_list()
    unknown = [v for v in unknown if v not in set(str_levels)]
    if unknown:
        problems.append(f"levels.{name}: value(s) not among the declared levels: {_sample(unknown)}")
        return None
    return out


def _normalize_int_wide(name: str, s: pl.Series, problems: list[str]) -> pl.Series | None:
    """The Int64 rule: Int32 if every value fits; else an ID-like column
    becomes text; else Float64 when every |x| <= 2^53; else refused."""
    v = s.drop_nulls()
    if v.len() == 0 or (v.min() >= -INT32_MAX and v.max() <= INT32_MAX):
        return s.cast(pl.Int32)
    if is_id_like(name, s):
        return s.cast(pl.String)
    if v.min() >= -FLOAT_EXACT_INT and v.max() <= FLOAT_EXACT_INT:
        return s.cast(pl.Float64)
    problems.append(f"column '{name}': integer values beyond +-2^53 cannot be stored exactly "
                    "(not ID-like, so not converted to text); convert or drop the column")
    return None


def _normalize_datetime(name: str, s: pl.Series, problems: list[str]) -> pl.Series | None:
    dt = s.dtype
    if dt.time_zone is None:
        s = s.dt.replace_time_zone("UTC")  # naive values are taken as UTC wall-clock times
    elif dt.time_zone != "UTC":
        s = s.dt.convert_time_zone("UTC")
    if dt.time_unit == "ns":
        sub_us = (s.dt.epoch("ns") % 1000 != 0).sum()
        if sub_us:
            problems.append(f"column '{name}': {sub_us} datetime value(s) have sub-microsecond precision")
            return None
    s = s.dt.cast_time_unit("us")
    us = s.dt.epoch("us").drop_nulls()
    if us.len() and (us.min() < DATETIME_MIN_US or us.max() >= DATETIME_MAX_US):
        problems.append(f"column '{name}': datetime value(s) outside [1900-01-01, 2100-01-01) UTC, "
                        "which R cannot hold to the microsecond")
        return None
    return s


def normalize(df: pl.DataFrame, levels: dict[str, list] | None = None) -> tuple[pl.DataFrame, list[dict]]:
    """Bring a data frame under the contract.

    `levels` maps a column to its full, ordered level list (the first is the
    reference); those columns become factors stored as plain strings, and
    every value must be a declared level. Categorical/Enum columns without
    declared levels become plain text (the caller decides on levels).

    Returns the normalized frame and the contract column list
    ([{name, type, levels?}], in column order). Raises ContractError listing
    every problem.
    """
    levels = levels or {}
    problems: list[str] = []
    for name in levels:
        if name not in df.columns:
            problems.append(f"levels.{name}: no such column")
    for name in df.columns:
        if not name or not name.strip():
            problems.append("a column has an empty name")
    out: dict[str, pl.Series] = {}
    cols: list[dict] = []
    for name in df.columns:
        s = df.get_column(name)
        dt = s.dtype
        if name in levels:
            new = _apply_levels(name, s, levels[name], problems)
            if new is not None:
                out[name] = new
                cols.append({"name": name, "type": "factor",
                             "levels": [str(v).lower() if isinstance(v, bool) else str(v) for v in levels[name]]})
            continue
        new = None
        if dt == pl.String or isinstance(dt, (pl.Categorical, pl.Enum)) or dt == pl.Null:
            new = s.cast(pl.String)
        elif dt == pl.Int32:
            v = s.drop_nulls()
            if v.len() and v.min() == -(2**31):
                problems.append(f"column '{name}': value -2147483648 is R's missing-integer code and cannot be stored")
            else:
                new = s
        elif dt in _INT_SMALL:
            new = s.cast(pl.Int32)
        elif dt in _INT_WIDE:
            new = _normalize_int_wide(name, s, problems)
        elif dt in (pl.Float32, pl.Float64):
            f = s.cast(pl.Float64)
            n_nan, n_inf = int(f.is_nan().sum()), int(f.is_infinite().sum())
            if n_nan or n_inf:
                problems.append(f"column '{name}': {n_nan} NaN and {n_inf} infinite value(s); "
                                "only null may mark a missing value")
            else:
                new = f
        elif dt == pl.Boolean or dt == pl.Date:
            new = s
        elif isinstance(dt, pl.Datetime):
            new = _normalize_datetime(name, s, problems)
        elif isinstance(dt, pl.Duration):
            problems.append(f"column '{name}': is a duration; store a number instead, "
                            "e.g. DATEDIFF('day', start, end)")
        else:
            problems.append(f"column '{name}': type {dt} is not allowed by the data contract")
        if new is not None:
            out[name] = new
            cols.append({"name": name, "type": contract_type(new.dtype)})
    if problems:
        raise ContractError(problems)
    return pl.DataFrame([out[c] for c in df.columns]), cols


# ------------------------------------------------------------------ hash v2


def _s(text: str) -> str:
    return f"S{len(text.encode('utf-8'))}:{text}"


def _value_tokens(s: pl.Series, ctype: str) -> list[str]:
    """Each value's canonical token (see docs/data-contract.md, Hash v2)."""
    if ctype in ("character", "factor"):
        tok = pl.format("S{}:{}", pl.col("x").str.len_bytes(), pl.col("x"))
    elif ctype == "integer":
        tok = pl.col("x").cast(pl.String)
    elif ctype == "date":
        tok = pl.col("x").cast(pl.Int32).cast(pl.String)
    elif ctype == "datetime":
        tok = pl.col("x").dt.epoch("us").cast(pl.String)
    elif ctype == "logical":
        tok = pl.when(pl.col("x")).then(pl.lit("T")).otherwise(pl.lit("F"))
    elif ctype == "numeric":
        vals = s.fill_null(0.0).to_list()
        hexed = struct.pack(f">{len(vals)}d", *vals).hex()
        toks = [hexed[i:i + 16] for i in range(0, len(hexed), 16)]
        for i in s.is_null().arg_true().to_list():
            toks[i] = "N"
        return toks
    else:
        raise ValueError(f"unknown contract type {ctype!r}")
    frame = pl.DataFrame({"x": s})
    return frame.select(pl.when(pl.col("x").is_null()).then(pl.lit("N")).otherwise(tok).alias("t"))["t"].to_list()


def hash_v2(df: pl.DataFrame, columns: list[dict]) -> str:
    """sha256v2 over the canonical text of a normalized frame. `columns` is
    the contract column list (name, type, levels for factors)."""
    if [c["name"] for c in columns] != df.columns:
        raise ValueError("hash_v2: contract columns do not match the frame's columns")
    h = hashlib.sha256()
    h.update(f"statrails-dataset-v2\nrows {df.height}\ncols {df.width}\n".encode("utf-8"))
    for col in columns:
        ctype = col["type"]
        header = f"C {_s(col['name'])} {ctype}"
        if ctype == "factor":
            header += f" {len(col['levels'])}" + "".join(" " + _s(lv) for lv in col["levels"])
        h.update((header + "\n").encode("utf-8"))
        toks = _value_tokens(df.get_column(col["name"]), ctype)
        if toks:
            h.update(("\n".join(toks) + "\n").encode("utf-8"))
    return HASH_PREFIX + h.hexdigest()


# ------------------------------------------------------------------ contract.json


def build_contract(df: pl.DataFrame, columns: list[dict]) -> dict:
    return {"contract_version": CONTRACT_VERSION, "n_rows": df.height,
            "hash": hash_v2(df, columns), "columns": columns}


def write_prepared(df: pl.DataFrame, columns: list[dict], out_dir: Path) -> dict:
    """Write data.parquet and contract.json into out_dir; return the contract."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    contract = build_contract(df, columns)
    df.write_parquet(out_dir / "data.parquet")
    (out_dir / "contract.json").write_text(json.dumps(contract, indent=2, ensure_ascii=False) + "\n", encoding="utf-8",
                                            newline="\n")
    return contract


def read_contract_json(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


# ------------------------------------------------------------------ checker


def check(parquet_path: Path, contract: dict) -> list[str]:
    """Conformance check of a parquet file against its contract. Returns the
    problems found (empty = conforms); each names its column."""
    problems: list[str] = []
    if contract.get("contract_version") != CONTRACT_VERSION:
        problems.append(f"contract_version is {contract.get('contract_version')!r}, expected {CONTRACT_VERSION}")
    try:
        df = pl.read_parquet(parquet_path)
    except Exception as e:  # unreadable file: nothing more to check
        return problems + [f"cannot read {Path(parquet_path).name}: {e}"]
    cols = contract.get("columns") or []
    names = [c.get("name") for c in cols]
    if any(not n for n in names):
        problems.append("contract: a column has an empty name")
    if len(set(names)) != len(names):
        problems.append("contract: duplicated column names")
    if names != df.columns:
        problems.append(f"columns differ: file has {df.columns}, contract has {names}")
    by_name = {c.get("name"): c for c in cols}
    for name in df.columns:
        s = df.get_column(name)
        col = by_name.get(name)
        ctype = (col or {}).get("type")
        stored = contract_type(s.dtype, has_levels=ctype == "factor")
        if stored is None:
            problems.append(f"column '{name}': parquet type {s.dtype} is not allowed by the data contract")
            continue
        if col is None:
            continue
        if ctype not in CONTRACT_TYPES:
            problems.append(f"column '{name}': unknown contract type {ctype!r}")
            continue
        if stored != ctype:
            problems.append(f"column '{name}': stored as {stored}, contract says {ctype}")
            continue
        if ctype == "numeric":
            n_nan, n_inf = int(s.is_nan().sum()), int(s.is_infinite().sum())
            if n_nan or n_inf:
                problems.append(f"column '{name}': {n_nan} NaN and {n_inf} infinite value(s)")
        if ctype == "integer" and s.drop_nulls().len() and s.drop_nulls().min() == -(2**31):
            problems.append(f"column '{name}': value -2147483648 is R's missing-integer code")
        if ctype == "datetime":
            us = s.dt.epoch("us").drop_nulls()
            if us.len() and (us.min() < DATETIME_MIN_US or us.max() >= DATETIME_MAX_US):
                problems.append(f"column '{name}': datetime value(s) outside [1900-01-01, 2100-01-01)")
        if ctype == "factor":
            levels = col.get("levels")
            if not isinstance(levels, list) or not all(isinstance(v, str) for v in levels):
                problems.append(f"column '{name}': factor levels must be a list of strings")
                continue
            if len(set(levels)) != len(levels):
                problems.append(f"column '{name}': duplicated factor levels")
            unknown = [v for v in s.drop_nulls().unique().sort().to_list() if v not in set(levels)]
            if unknown:
                problems.append(f"column '{name}': value(s) not among the levels: {_sample(unknown)}")
        elif "levels" in col:
            problems.append(f"column '{name}': levels given for a {ctype} column")
    if contract.get("n_rows") is not None and contract["n_rows"] != df.height:
        problems.append(f"n_rows: file has {df.height}, contract says {contract['n_rows']}")
    if not problems and contract.get("hash") is not None:
        got = hash_v2(df, cols)
        if got != contract["hash"]:
            problems.append(f"hash: file gives {got}, contract says {contract['hash']}")
    return problems
