"""Recipe steps, applied in order to a polars frame.

  filter:        SQL boolean expression; rows where it is false or null are dropped
  derive:        {column: SQL expression}, applied one at a time in order
  pivot_longer:  {columns: glob | [names], names_to, values_to, names_pattern?}
  levels:        {column: [level, ...]}  (first = reference); applied at normalize
  select / drop: [column, ...]
  na_values:     [value, ...] for every column, or {column: [value, ...]}

SQL is polars' dialect (`polars.sql_expr`). Errors name the dataset, the
step and the expression.
"""

from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass, field

import polars as pl


class StepError(RuntimeError):
    pass


@dataclass
class StepState:
    """What the steps decide besides the frame itself."""
    declared_levels: dict[str, list] = field(default_factory=dict)
    derived: dict[str, str] = field(default_factory=dict)  # column -> SQL, for `data check` cross-tabs
    touched: set[str] = field(default_factory=set)  # columns written by derive or pivot (source levels no longer apply)
    # Optional on_derive(col, expr, inputs, result): `data check` uses it to
    # show each derived column against the columns it reads.
    on_derive: object = None


def _where(ds_id: str, i: int, kind: str, detail: str = "") -> str:
    return f"dataset '{ds_id}', step {i} ({kind}{' ' + detail if detail else ''})"


def apply_na_values(df: pl.DataFrame, na_values, ds_id: str, where: str = "na_values") -> pl.DataFrame:
    """Set the listed values to null: a list applies to every column, a
    mapping to the named columns. Text columns compare as text, numeric
    columns as numbers."""
    if not na_values:
        return df
    if isinstance(na_values, dict):
        targets = na_values
        unknown = [c for c in targets if c not in df.columns]
        if unknown:
            raise StepError(f"dataset '{ds_id}', {where}: no column named {', '.join(unknown)}")
    else:
        targets = {c: na_values for c in df.columns}
    exprs = []
    for name, values in targets.items():
        dtype = df.schema[name]
        if dtype == pl.String:
            vals = [str(v) for v in values]
            probe = pl.col(name)
        elif dtype.is_numeric():
            vals = []
            for v in values:
                try:
                    vals.append(float(v))
                except (TypeError, ValueError):
                    continue
            probe = pl.col(name).cast(pl.Float64)
        else:
            continue
        if vals:
            exprs.append(pl.when(probe.is_in(vals)).then(None).otherwise(pl.col(name)).alias(name))
    return df.with_columns(exprs) if exprs else df


def _sql(expr: str, where: str) -> pl.Expr:
    try:
        return pl.sql_expr(expr)
    except Exception as e:
        raise StepError(f"{where}: cannot parse {expr!r}: {e}") from e


def _pivot_longer(df: pl.DataFrame, arg: dict, where: str) -> pl.DataFrame:
    cols = arg["columns"]
    if isinstance(cols, str):
        on = [c for c in df.columns if fnmatch.fnmatchcase(c, cols)]
    else:
        missing = [c for c in cols if c not in df.columns]
        if missing:
            raise StepError(f"{where}: no column named {', '.join(missing)}")
        on = list(cols)
    if not on:
        raise StepError(f"{where}: columns {cols!r} match no column")
    names_to, values_to = arg["names_to"], arg["values_to"]
    index = [c for c in df.columns if c not in on]
    for new in (names_to, values_to):
        if new in index:
            raise StepError(f"{where}: '{new}' already names a column that is kept")
    dtypes = {df.schema[c] for c in on}
    if len(dtypes) > 1 and all(t.is_numeric() for t in dtypes):
        # Mixed numbers (e.g. one CSV column read as integers, another as
        # decimals) share one type: Float64 if any is a decimal, else Int64.
        common = pl.Float64 if any(t.is_float() for t in dtypes) else pl.Int64
        df = df.with_columns(pl.col(on).cast(common))
    elif len(dtypes) > 1:
        raise StepError(f"{where}: the columns to pivot have different types ({', '.join(sorted(map(str, dtypes)))}); "
                        "make them the same with a derive step first")
    row, order = "__statrails_row", "__statrails_col"
    long = (df.with_row_index(row)
            .unpivot(on=on, index=[row] + index, variable_name=names_to, value_name=values_to)
            .with_columns(pl.col(names_to).replace_strict(on, list(range(len(on))), return_dtype=pl.Int32).alias(order))
            .sort([row, order], maintain_order=True)
            .drop([row, order]))
    pattern = arg.get("names_pattern")
    if pattern:
        try:
            rx = re.compile(pattern)
        except re.error as e:
            raise StepError(f"{where}: names_pattern {pattern!r} is not a valid regular expression: {e}") from e
        if rx.groups != 1:
            raise StepError(f"{where}: names_pattern must have exactly one capture group")
        bad = [c for c in on if not rx.fullmatch(c)]
        if bad:
            raise StepError(f"{where}: names_pattern {pattern!r} does not match {', '.join(bad)}")
        mapping = {c: rx.fullmatch(c).group(1) for c in on}
        if len(set(mapping.values())) != len(mapping):
            raise StepError(f"{where}: names_pattern {pattern!r} gives the same name to two columns")
        long = long.with_columns(pl.col(names_to).replace_strict(mapping, return_dtype=pl.String))
    return long.select(index + [names_to, values_to])


def apply_steps(ds_id: str, df: pl.DataFrame, steps: list[dict], state: StepState | None = None) -> tuple[pl.DataFrame, StepState]:
    state = state or StepState()
    for i, step in enumerate(steps, 1):
        (kind, arg), = step.items()
        if kind == "filter":
            where = _where(ds_id, i, kind)
            e = _sql(arg, where)
            try:
                df = df.filter(e)
            except Exception as err:
                raise StepError(f"{where}: {arg!r} failed: {err}") from err
        elif kind == "derive":
            for col, expr in arg.items():
                where = _where(ds_id, i, kind, col)
                e = _sql(expr, where)
                inputs = None
                if state.on_derive is not None:
                    inputs = df.select([c for c in dict.fromkeys(e.meta.root_names()) if c in df.columns])
                try:
                    df = df.with_columns(e.alias(col))
                except Exception as err:
                    raise StepError(f"{where}: {expr!r} failed: {err}") from err
                if isinstance(df.schema[col], pl.Duration):
                    raise StepError(f"{where}: {expr!r} gives a duration; store a number instead, "
                                    "e.g. DATEDIFF('day', start, end)")
                if state.on_derive is not None:
                    state.on_derive(col, expr, inputs, df.get_column(col))
                state.derived[col] = expr
                state.touched.add(col)
                state.declared_levels.pop(col, None)
        elif kind == "pivot_longer":
            where = _where(ds_id, i, kind)
            before = set(df.columns)
            df = _pivot_longer(df, arg, where)
            for col in before - set(df.columns):
                state.declared_levels.pop(col, None)
                state.derived.pop(col, None)
            state.touched.update({arg["names_to"], arg["values_to"]})
        elif kind == "levels":
            where = _where(ds_id, i, kind)
            missing = [c for c in arg if c not in df.columns]
            if missing:
                raise StepError(f"{where}: no column named {', '.join(missing)}")
            state.declared_levels.update({c: list(v) for c, v in arg.items()})
        elif kind in ("select", "drop"):
            where = _where(ds_id, i, kind)
            missing = [c for c in arg if c not in df.columns]
            if missing:
                raise StepError(f"{where}: no column named {', '.join(missing)}")
            if len(set(arg)) != len(arg):
                raise StepError(f"{where}: a column is listed twice")
            df = df.select(arg) if kind == "select" else df.drop(arg)
            for col in list(state.declared_levels):
                if col not in df.columns:
                    del state.declared_levels[col]
            for col in list(state.derived):
                if col not in df.columns:
                    del state.derived[col]
        elif kind == "na_values":
            df = apply_na_values(df, arg, ds_id, _where(ds_id, i, kind).split(", ", 1)[1])
    return df, state
