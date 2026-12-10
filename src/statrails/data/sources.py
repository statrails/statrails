"""Source adapters: turn a dataset's `source:` into a polars frame.

Every adapter returns a SourceData: the frame, the column labels the source
carried (SAS/SPSS/Stata labels, R "label" attributes), and the factor levels
the source carried (`levels_source: source`):
  - R sources (pkg::name, inline R, prep.R): runtime/R/load_source.R writes a
    levels sidecar for every factor;
  - parquet files (and prep.py output, which is parquet): polars Enum
    categories, else the arrow dictionary of a dictionary-encoded column
    (R factors, pandas categoricals) when every chunk agrees on it;
  - SAS/SPSS/Stata/CSV/Excel carry no level lists.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

import polars as pl

from statrails.data.spec import DatasetSpec, SpecError
from statrails.paths import RUNTIME_R_DIR


@dataclass
class SourceData:
    df: pl.DataFrame
    labels: dict[str, str] = field(default_factory=dict)
    levels: dict[str, list[str]] = field(default_factory=dict)
    ordered: dict[str, bool] = field(default_factory=dict)  # informational: loaders make factors unordered
    warnings: list[str] = field(default_factory=list)


class SourceError(RuntimeError):
    """A source that could not be read; the message names the dataset."""


def _fail(spec: DatasetSpec, msg: str) -> SourceError:
    return SourceError(f"dataset '{spec.id}': {msg}")


# ------------------------------------------------------------------ files


def read_parquet_levels(path: Path) -> SourceData:
    """A parquet file with the level lists it stores: Enum categories, else a
    dictionary column's arrow dictionary when all chunks share it."""
    df = pl.read_parquet(path)
    out = SourceData(df=df)
    dict_cols = [n for n, t in df.schema.items() if isinstance(t, (pl.Categorical, pl.Enum))]
    if not dict_cols:
        return out
    arrow_dicts: dict[str, tuple[list | None, bool]] = {}
    import pyarrow.parquet as pq

    table = pq.read_table(path, columns=[n for n in dict_cols if not isinstance(df.schema[n], pl.Enum)])
    for name in table.column_names:
        col = table.column(name)
        import pyarrow as pa

        if not pa.types.is_dictionary(col.type):
            arrow_dicts[name] = (None, False)
            continue
        dicts = [c.dictionary.to_pylist() for c in col.chunks]
        same = all(d == dicts[0] for d in dicts) if dicts else False
        arrow_dicts[name] = (dicts[0] if same else None, bool(col.type.ordered))
    for name in dict_cols:
        dtype = df.schema[name]
        if isinstance(dtype, pl.Enum):
            out.levels[name] = [str(v) for v in dtype.categories.to_list()]
            out.ordered[name] = True
            continue
        levels, ordered = arrow_dicts.get(name, (None, False))
        if levels is None or any(v is None for v in levels):
            out.warnings.append(f"column '{name}': the file stores no single level list (it differs between "
                                "row groups), so its levels are inferred; declare them with a `levels:` step")
            continue
        out.levels[name] = [str(v) for v in levels]
        out.ordered[name] = ordered
    return out


def read_data_file(path, fmt: str, na_values=None) -> tuple[pl.DataFrame, dict]:
    """Read a data file into polars: (frame, column labels). The exported
    prep.py inlines this function, so it uses polars and pyreadstat only."""
    if fmt == "csv":
        null_values = [str(v) for v in na_values] if isinstance(na_values, list) else None
        return pl.read_csv(path, infer_schema_length=None, null_values=null_values), {}
    if fmt == "parquet":
        return pl.read_parquet(path), {}
    if fmt == "excel":
        return pl.read_excel(path), {}
    import pyreadstat

    reader = {"sas7bdat": pyreadstat.read_sas7bdat, "xpt": pyreadstat.read_xport,
              "sav": pyreadstat.read_sav, "dta": pyreadstat.read_dta}[fmt]
    df, meta = reader(str(path), output_format="polars")
    # Native missing values arrive as NaN: the contract's missing value is null.
    df = df.with_columns(pl.col(pl.Float32, pl.Float64).fill_nan(None))
    labels = {k: v for k, v in (meta.column_names_to_labels or {}).items() if isinstance(v, str) and v.strip()}
    return df, labels


def read_file(spec: DatasetSpec) -> SourceData:
    path = spec.source_path
    if not path.is_file():
        raise _fail(spec, f"source file not found: {spec.source}")
    try:
        if spec.file_format == "parquet":
            return read_parquet_levels(path)
        df, labels = read_data_file(path, spec.file_format, spec.na_values)
    except Exception as e:
        raise _fail(spec, f"cannot read {path.name}: {e}") from e
    return SourceData(df=df, labels=labels)


# ------------------------------------------------------------------ R and scripts


def _run_r_source(spec: DatasetSpec, request: dict, work: Path) -> SourceData:
    from statrails.worker.runtimes import r_runtime

    out_parquet, out_sidecar = work / "source.parquet", work / "levels.json"
    req = dict(request, out_parquet=str(out_parquet), out_sidecar=str(out_sidecar))
    req_file = work / "request.json"
    req_file.write_text(json.dumps(req), encoding="utf-8")
    home = work / "home"
    home.mkdir()
    launch = r_runtime().launch_spec(RUNTIME_R_DIR / "load_source.R", [str(req_file)], home=home)
    proc = subprocess.run(launch.argv, env=launch.env, cwd=launch.cwd, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=600)
    if proc.returncode != 0:
        raise _fail(spec, f"R source stage failed:\n{(proc.stderr or proc.stdout)[-2000:]}")
    side = json.loads(out_sidecar.read_text(encoding="utf-8"))
    data = SourceData(df=pl.read_parquet(out_parquet), labels=dict(side.get("labels") or {}))
    for name, info in (side.get("levels") or {}).items():
        data.levels[name] = [str(v) for v in info["levels"]]
        data.ordered[name] = bool(info.get("ordered"))
    return data


def _run_prep_py(spec: DatasetSpec, work: Path) -> SourceData:
    script = spec.source_path
    if not script.is_file():
        raise _fail(spec, f"source script not found: {spec.source}")
    out = work / "source.parquet"
    proc = subprocess.run([sys.executable, str(script), str(out)], cwd=script.parent, capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=600)
    if proc.returncode != 0:
        raise _fail(spec, f"source script {script.name} failed:\n{(proc.stderr or proc.stdout)[-2000:]}")
    if not out.is_file():
        raise _fail(spec, f"source script {script.name} wrote no parquet file to the path given as its first argument")
    return read_parquet_levels(out)


def load(spec: DatasetSpec) -> SourceData:
    """Read a source dataset (not a view)."""
    if spec.view_of is not None:
        raise ValueError("views are read from their parent's prepared data")
    kind = spec.source_kind
    if kind == "file":
        return read_file(spec)
    with tempfile.TemporaryDirectory(prefix="statrails-source-", ignore_cleanup_errors=True) as tmp:
        work = Path(tmp)
        if kind == "prep_py":
            return _run_prep_py(spec, work)
        if kind == "prep_r":
            if not spec.source_path.is_file():
                raise _fail(spec, f"source script not found: {spec.source}")
            return _run_r_source(spec, {"script": str(spec.source_path), "derive": {}}, work)
        if kind in ("r_pkg", "r_expr"):
            return _run_r_source(spec, {"source": spec.source, "derive": spec.r_derive}, work)
    raise SpecError(f"dataset '{spec.id}': unknown source kind {kind!r}")
