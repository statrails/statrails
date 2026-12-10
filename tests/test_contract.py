"""The data contract (docs/data-contract.md): hash v2 in Python and R, the
conformance checker, normalize(), and the R loader read_contract().

Runs on the test server and, because the v1 hash bug was Windows-only, also
locally on Windows (plan: M0 and before PR1)."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import shutil
import struct
from pathlib import Path

import polars as pl
import pytest

from statrails.data import contract as C
from statrails.paths import RUNTIME_R_DIR

from conftest import run_r

FIXTURES = Path(__file__).parent / "fixtures" / "contract"
FIXTURE_NAMES = sorted(p.name.removesuffix(".contract.json") for p in FIXTURES.glob("*.contract.json"))
MISROUNDED_BITS = ["3bc3fbddeda0b8c8", "be2991dfc64eae64", "3befcc502f28ea5e"]

# Reads every <name>.parquet + <name>.contract.json in a directory with
# read_contract(), and reports per fixture: hash v2, column types, factor
# levels and whether any factor is ordered. With an output directory it also
# writes each frame back as plain parquet (factors as text): the R -> Python trip.
R_SCRIPT = r"""
args <- commandArgs(trailingOnly = TRUE)
source(file.path(args[1], "canonical.R"))
dir <- args[2]
outdir <- if (length(args) >= 3) args[3] else ""
res <- list()
for (cj in sort(list.files(dir, pattern = "\\.contract\\.json$", full.names = TRUE))) {
  name <- sub("\\.contract\\.json$", "", basename(cj))
  d <- read_contract(file.path(dir, paste0(name, ".parquet")), cj)
  res[[name]] <- list(
    hash = dataset_hash_v2(d),
    types = as.list(vapply(d, column_type, "")),
    levels = lapply(Filter(is.factor, d), levels),
    ordered = any(vapply(d, is.ordered, NA)),
    tz = as.list(vapply(Filter(function(x) inherits(x, "POSIXct"), d), function(x) attr(x, "tzone"), "")))
  if (nzchar(outdir)) {
    plain <- d
    for (n in names(plain)) if (is.factor(plain[[n]])) plain[[n]] <- as.character(plain[[n]])
    arrow::write_parquet(plain, file.path(outdir, paste0(name, ".parquet")))
  }
}
cat(jsonlite::toJSON(res, auto_unbox = TRUE, null = "null"))
"""


def r_read(tmp_path: Path, data_dir: Path, out_dir: Path | None = None) -> dict:
    script = tmp_path / "read_contract_test.R"
    script.write_text(R_SCRIPT, encoding="utf-8")
    args = [str(RUNTIME_R_DIR), str(data_dir)] + ([str(out_dir)] if out_dir else [])
    proc = run_r(script, args, home=tmp_path, timeout=300)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def r_error(tmp_path: Path, data_dir: Path) -> str:
    script = tmp_path / "read_contract_test.R"
    script.write_text(R_SCRIPT, encoding="utf-8")
    proc = run_r(script, [str(RUNTIME_R_DIR), str(data_dir)], home=tmp_path, timeout=120)
    assert proc.returncode != 0, proc.stdout
    return proc.stderr


def write_case(dir_: Path, name: str, df: pl.DataFrame, levels: dict | None = None) -> dict:
    df, cols = C.normalize(df, levels)
    contract = C.write_prepared(df, cols, dir_ / f".{name}")
    (dir_ / f".{name}" / "data.parquet").replace(dir_ / f"{name}.parquet")
    (dir_ / f".{name}" / "contract.json").replace(dir_ / f"{name}.contract.json")
    (dir_ / f".{name}").rmdir()
    return contract


def fixture_contract(name: str) -> dict:
    return C.read_contract_json(FIXTURES / f"{name}.contract.json")


# ------------------------------------------------------------------ hash v2


def test_canonical_text_is_pinned():
    """The canonical text format, written out by hand (docs/data-contract.md)."""
    df = pl.DataFrame({"s": ["a", None], "x": [1.5, None]})
    df, cols = C.normalize(df, {"s": ["b", "a"]})
    text = ("statrails-dataset-v2\nrows 2\ncols 2\n"
            "C S1:s factor 2 S1:b S1:a\nS1:a\nN\n"
            "C S1:x numeric\n3ff8000000000000\nN\n")
    assert C.hash_v2(df, cols) == "sha256v2:" + hashlib.sha256(text.encode()).hexdigest()


def test_fixtures_present():
    assert len(FIXTURE_NAMES) >= 10


@pytest.mark.parametrize("name", FIXTURE_NAMES)
def test_fixture_conforms_and_python_hash_matches(name):
    contract = fixture_contract(name)
    assert C.check(FIXTURES / f"{name}.parquet", contract) == []
    df = pl.read_parquet(FIXTURES / f"{name}.parquet")
    assert C.hash_v2(df, contract["columns"]) == contract["hash"]


def test_r_and_python_hash_agree_on_every_fixture(tmp_path):
    got = r_read(tmp_path, FIXTURES)
    assert sorted(got) == FIXTURE_NAMES
    for name in FIXTURE_NAMES:
        assert got[name]["hash"] == fixture_contract(name)["hash"], name


def test_misrounded_doubles_hash_alike(tmp_path):
    """The 3 doubles Windows R misformats with %.17g: one-column tables, each
    hashed by Python and R."""
    for i, h in enumerate(MISROUNDED_BITS):
        x = struct.unpack(">d", bytes.fromhex(h))[0]
        write_case(tmp_path, f"d{i}", pl.DataFrame({"x": [x]}))
    got = r_read(tmp_path, tmp_path)
    for i in range(3):
        assert got[f"d{i}"]["hash"] == C.read_contract_json(tmp_path / f"d{i}.contract.json")["hash"]


def test_hash_distinguishes_lookalikes():
    def h(df, levels=None):
        d, cols = C.normalize(df, levels)
        return C.hash_v2(d, cols)

    assert h(pl.DataFrame({"x": [0.0]})) != h(pl.DataFrame({"x": [-0.0]}))
    assert h(pl.DataFrame({"s": [""]})) != h(pl.DataFrame({"s": [None]}, schema={"s": pl.String}))
    assert h(pl.DataFrame({"s": ["a\nb", "c"]})) != h(pl.DataFrame({"s": ["a", "b\nc"]}))
    assert h(pl.DataFrame({"s": ["N"]})) != h(pl.DataFrame({"s": [None]}, schema={"s": pl.String}))
    assert h(pl.DataFrame({"s": ["a"]}), {"s": ["a", "b"]}) != h(pl.DataFrame({"s": ["a"]}), {"s": ["b", "a"]})
    assert h(pl.DataFrame({"s": ["a"]}), {"s": ["a"]}) != h(pl.DataFrame({"s": ["a"]}))


# ------------------------------------------------------------------ R loader


def test_r_loader_keeps_level_order_and_unused_levels(tmp_path):
    got = r_read(tmp_path, FIXTURES)
    assert got["levels_order"]["levels"]["arm"] == ["Placebo", "Low", "High", "Unused"]
    assert got["visits"]["levels"]["visit"] == [f"VIS{i}" for i in range(1, 11)]
    assert not any(v["ordered"] for v in got.values())
    assert got["datetimes"]["tz"] == {"t": "UTC", "naive": "UTC"}
    assert got["mixed"]["types"] == {"id": "character", "grp": "factor", "i": "integer", "f": "numeric",
                                     "b": "logical", "d": "date"}


def test_round_trip_r_to_python_keeps_types_and_hash(tmp_path):
    """Python-written fixtures -> R loader -> R writes plain parquet -> the
    Python checker accepts it against the same contract (types, levels, hash)."""
    out = tmp_path / "back"
    out.mkdir()
    r_read(tmp_path, FIXTURES, out)
    for name in FIXTURE_NAMES:
        assert C.check(out / f"{name}.parquet", fixture_contract(name)) == [], name


def test_r_loader_refuses_int64(tmp_path):
    pl.DataFrame({"x": pl.Series([1, 2**40], dtype=pl.Int64)}).write_parquet(tmp_path / "bad.parquet")
    (tmp_path / "bad.contract.json").write_text(json.dumps(
        {"contract_version": 1, "columns": [{"name": "x", "type": "integer"}]}), encoding="utf-8")
    assert "column 'x'" in r_error(tmp_path, tmp_path)


def test_r_loader_refuses_value_outside_levels(tmp_path):
    pl.DataFrame({"g": ["a", "zz"]}).write_parquet(tmp_path / "bad.parquet")
    (tmp_path / "bad.contract.json").write_text(json.dumps(
        {"contract_version": 1, "columns": [{"name": "g", "type": "factor", "levels": ["a"]}]}), encoding="utf-8")
    err = r_error(tmp_path, tmp_path)
    assert "column 'g'" in err and "zz" in err


# ------------------------------------------------------------------ checker


def _check_one(tmp_path: Path, series: pl.Series, ctype: str, **extra) -> list[str]:
    path = tmp_path / "c.parquet"
    pl.DataFrame({"col_x": series}).write_parquet(path)
    return C.check(path, {"contract_version": 1, "columns": [{"name": "col_x", "type": ctype, **extra}]})


@pytest.mark.parametrize("series,ctype,extra", [
    (pl.Series(["a", "b"], dtype=pl.Categorical), "factor", {"levels": ["a", "b"]}),
    (pl.Series(["a", "b"], dtype=pl.Enum(["a", "b"])), "factor", {"levels": ["a", "b"]}),
    (pl.Series([1, 2], dtype=pl.Int64), "integer", {}),
    (pl.Series([1.0, float("nan")]), "numeric", {}),
    (pl.Series([1.0, float("inf")]), "numeric", {}),
    (pl.Series([dt.datetime(2024, 1, 1)]), "datetime", {}),
    (pl.Series([dt.timedelta(days=1)]), "numeric", {}),
    (pl.Series(["a", "c"]), "factor", {"levels": ["a", "b"]}),
    (pl.Series([1, 2], dtype=pl.Int32), "numeric", {}),
])
def test_checker_refuses_illegal_columns(tmp_path, series, ctype, extra):
    problems = _check_one(tmp_path, series, ctype, **extra)
    assert problems and any("col_x" in p for p in problems), problems


def test_checker_refuses_wrong_hash(tmp_path):
    contract = dict(fixture_contract("mixed"), hash="sha256v2:" + "0" * 64)
    shutil.copy(FIXTURES / "mixed.parquet", tmp_path / "m.parquet")
    assert any(p.startswith("hash:") for p in C.check(tmp_path / "m.parquet", contract))


# ------------------------------------------------------------------ normalize


def test_int64_rule():
    df = pl.DataFrame({
        "SUBJID": pl.Series([2**40, 2**40 + 1], dtype=pl.Int64),  # ID-like by name
        "big": pl.Series([2**40, 2**40], dtype=pl.Int64),  # 1 distinct of 2: not ID-like
        "fits": pl.Series([1, None], dtype=pl.Int64),
    })
    out, cols = C.normalize(df)
    assert out.schema == {"SUBJID": pl.String, "big": pl.Float64, "fits": pl.Int32}
    assert out["SUBJID"].to_list() == [str(2**40), str(2**40 + 1)]
    with pytest.raises(C.ContractError, match="'huge'"):
        C.normalize(pl.DataFrame({"huge": pl.Series([2**60, 2**60], dtype=pl.Int64)}))


def test_int32_min_is_refused():
    with pytest.raises(C.ContractError, match="'x'.*-2147483648"):
        C.normalize(pl.DataFrame({"x": pl.Series([-(2**31)], dtype=pl.Int32)}))


def test_normalize_refuses_nan_and_duration():
    with pytest.raises(C.ContractError) as e:
        C.normalize(pl.DataFrame({"f": [1.0, float("nan")], "d": [dt.timedelta(days=1), None]}))
    assert any("'f'" in p and "NaN" in p for p in e.value.problems)
    assert any("'d'" in p and "DATEDIFF" in p for p in e.value.problems)


def test_normalize_datetimes_to_utc_microseconds():
    ny = pl.Series([dt.datetime(2024, 3, 10, 3, 30)]).dt.replace_time_zone("America/New_York")
    out, cols = C.normalize(pl.DataFrame({"ny": ny, "naive": [dt.datetime(2024, 3, 10, 2, 30)]}))
    assert cols == [{"name": "ny", "type": "datetime"}, {"name": "naive", "type": "datetime"}]
    # Compared as epoch microseconds: Python on Windows has no tzdata for "UTC".
    epoch_us = lambda *a: int(dt.datetime(*a, tzinfo=dt.timezone.utc).timestamp()) * 10**6  # noqa: E731
    assert out["ny"].dt.epoch("us").to_list() == [epoch_us(2024, 3, 10, 7, 30)]
    assert out["naive"].dt.epoch("us").to_list() == [epoch_us(2024, 3, 10, 2, 30)]
    ns = pl.Series([1], dtype=pl.Int64).cast(pl.Datetime("ns"))
    with pytest.raises(C.ContractError, match="sub-microsecond"):
        C.normalize(pl.DataFrame({"t": ns}))
    with pytest.raises(C.ContractError, match="1900"):
        C.normalize(pl.DataFrame({"t": [dt.datetime(1850, 1, 1)]}))


def test_normalize_levels():
    out, cols = C.normalize(pl.DataFrame({"g": pl.Series(["b", "a"], dtype=pl.Categorical), "dose": [10, 0]}),
                            {"g": ["b", "a", "c"], "dose": [0, 10, 20]})
    assert out.schema == {"g": pl.String, "dose": pl.String}
    assert cols[0]["levels"] == ["b", "a", "c"] and cols[1]["levels"] == ["0", "10", "20"]
    with pytest.raises(C.ContractError, match=r"levels\.g.*'z'"):
        C.normalize(pl.DataFrame({"g": ["a", "z"]}), {"g": ["a"]})
    with pytest.raises(C.ContractError, match=r"levels\.nope: no such column"):
        C.normalize(pl.DataFrame({"g": ["a"]}), {"nope": ["a"]})
    with pytest.raises(C.ContractError, match="duplicated"):
        C.normalize(pl.DataFrame({"g": ["a"]}), {"g": ["a", "a"]})
