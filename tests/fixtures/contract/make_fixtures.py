"""Regenerate the data-contract fixtures (docs/data-contract.md).

    python tests/fixtures/contract/make_fixtures.py

Each fixture is <name>.parquet (plain values, as the engine writes them) plus
<name>.contract.json whose `hash` is the expected hash v2. tests/test_contract.py
checks that Python and R both reproduce every hash, so regenerating is only
needed when a fixture is added or changed on purpose.
"""

from __future__ import annotations

import datetime as dt
import random
import struct
import sys
from pathlib import Path

import polars as pl

from statrails.data.contract import normalize, write_prepared

HERE = Path(__file__).parent

# Three doubles that Windows R's sprintf("%.17g") misrounded in the v1 hash
# (research 2026-12-10), given by their exact IEEE-754 bits.
MISROUNDED_BITS = ["3bc3fbddeda0b8c8", "be2991dfc64eae64", "3befcc502f28ea5e"]


def from_bits(h: str) -> float:
    return struct.unpack(">d", bytes.fromhex(h))[0]


def random_doubles(n: int = 5000) -> list[float]:
    rng = random.Random(20261210)
    out = []
    for _ in range(n):
        if rng.random() < 0.5:
            out.append(rng.random() * 10 ** rng.randint(-30, 30) * rng.choice((-1, 1)))
        else:
            out.append(round(rng.gauss(50, 20), rng.randint(0, 4)))
    return out


def fixtures() -> dict[str, tuple[pl.DataFrame, dict]]:
    """name -> (raw frame, levels); each goes through normalize()."""
    utc = dt.timezone.utc
    doubles = ([-0.0, 0.0, 0.1, 0.1 + 0.2, 1 / 3, 1e-300, 1e22, 1e23, 5e-324, 2.2250738585072014e-308,
                1.7976931348623157e308, 2.0**53 + 2, -2.5e-8, None]
               + [from_bits(h) for h in MISROUNDED_BITS] + random_doubles())
    ny = pl.Series([dt.datetime(2024, 3, 10, 3, 30), dt.datetime(2024, 11, 3, 1, 30)]).dt.replace_time_zone(
        "America/New_York", ambiguous="earliest")
    return {
        "levels_order": (pl.DataFrame({
            "arm": ["High", "Low", None, "Placebo", "High", "Low"],
            "n": pl.Series([1, 2, 3, 4, 5, 6], dtype=pl.Int32),
        }), {"arm": ["Placebo", "Low", "High", "Unused"]}),
        "visits": (pl.DataFrame({
            "visit": ["VIS10", "VIS2", "VIS1", "VIS2", "VIS10", "VIS9", "VIS3"],
        }), {"visit": [f"VIS{i}" for i in range(1, 11)]}),
        "int_nulls": (pl.DataFrame({
            "x": pl.Series([1, None, 3, -2147483647, 2147483647, 0, None], dtype=pl.Int32),
            "small": pl.Series([1, 2, None, -128, 127, 0, 5], dtype=pl.Int8),
        }), {}),
        "doubles": (pl.DataFrame({"x": pl.Series(doubles, dtype=pl.Float64)}), {}),
        "strings": (pl.DataFrame({
            "s": ["", None, "é", "日本語", "line1\nline2", "tab\there", "S3:abc", "N", "😀", "a b"],
        }), {}),
        "dates": (pl.DataFrame({
            "d": [dt.date(1969, 12, 31), dt.date(1970, 1, 1), dt.date(1970, 1, 2), dt.date(1900, 1, 1),
                  dt.date(2099, 12, 31), dt.date(1582, 10, 15), None, dt.date(2024, 2, 29)],
        }), {}),
        "datetimes": (pl.DataFrame({
            "t": pl.concat([
                pl.Series([dt.datetime(1969, 12, 31, 23, 59, 59, 500000, tzinfo=utc),
                           dt.datetime(1970, 1, 1, tzinfo=utc),
                           dt.datetime(1900, 1, 1, 0, 0, 0, 1, tzinfo=utc),
                           dt.datetime(2099, 12, 31, 23, 59, 59, 999999, tzinfo=utc),
                           dt.datetime(2024, 1, 1, 12, 34, 56, 123456, tzinfo=utc),
                           None]).dt.cast_time_unit("us"),
                ny.dt.convert_time_zone("UTC").dt.cast_time_unit("us"),
            ]),
            # A wall-clock time inside New York's 2024 spring-forward gap; naive
            # values are taken as UTC.
            "naive": pl.Series([dt.datetime(2024, 3, 10, 2, 30)] * 8),
        }), {}),
        "logical": (pl.DataFrame({"b": [True, False, None, True]}), {}),
        "int64_oversized": (pl.DataFrame({
            "USUBJID": pl.Series([2**40 + i for i in range(6)], dtype=pl.Int64),
            # 3 distinct of 6: not ID-like (the ratio must exceed 0.5), so float64.
            "big": pl.Series([2**40, 2**40, -(2**53), 2**53, 2**40, 2**40], dtype=pl.Int64),
            "fits": pl.Series([1, 2, 3, None, 5, 6], dtype=pl.Int64),
        }), {}),
        "mixed": (pl.DataFrame({
            "id": ["a", "b", "c"],
            "grp": ["B", "A", "B"],
            "i": pl.Series([1, None, 3], dtype=pl.Int32),
            "f": [1.5, None, -0.0],
            "b": [True, None, False],
            "d": [dt.date(2020, 1, 1), None, dt.date(1960, 6, 15)],
        }), {"grp": ["B", "A"]}),
        "empty": (pl.DataFrame({"s": pl.Series([], dtype=pl.String), "x": pl.Series([], dtype=pl.Float64)}),
                  {"s": ["only"]}),
    }


def main() -> None:
    for name, (raw, levels) in fixtures().items():
        df, cols = normalize(raw, levels)
        tmp = HERE / f".{name}"
        contract = write_prepared(df, cols, tmp)
        (tmp / "data.parquet").replace(HERE / f"{name}.parquet")
        (tmp / "contract.json").replace(HERE / f"{name}.contract.json")
        tmp.rmdir()
        print(f"{name:18} {df.height:5} rows  {contract['hash']}")


if __name__ == "__main__":
    sys.exit(main())
