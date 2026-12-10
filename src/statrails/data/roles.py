"""Column-role contracts, checked when a dataset is prepared (ported from
check_role_contracts in the former runtime/R/prepare_dataset.R, same messages).

  time        numeric, >= 0
  event       0/1 (1 = event): integer, or whole-valued numeric (as SAS/XPT
              store it), stored as integer
  event_type  factor: censoring level first, then 2+ event types
  subject_id  no missing values; one row per subject, or one row per
              (subject, visit) when the dataset also marks visit
  visit       factor (level order = time order), no missing values
"""

from __future__ import annotations

import polars as pl

from statrails.roletypes import COLUMN_ROLES


class RoleError(RuntimeError):
    pass


def _type_of(cols: list[dict], name: str) -> str:
    return next(c["type"] for c in cols if c["name"] == name)


def check_role_contracts(ds_id: str, df: pl.DataFrame, cols: list[dict], roles: dict[str, str]) -> tuple[pl.DataFrame, list[dict]]:
    """Check each marked column role on a normalized frame. Returns the frame
    and contract columns, with a whole-valued numeric event column stored as
    integer. Raises RoleError naming the dataset."""

    def fail(msg: str) -> RoleError:
        return RoleError(f"dataset '{ds_id}': {msg}")

    for role, col in roles.items():
        if role not in COLUMN_ROLES:
            raise fail(f"unknown column role '{role}'")
        if col not in df.columns:
            raise fail(f"column_roles.{role}: no column '{col}'")
        x = df.get_column(col)
        ctype = _type_of(cols, col)
        if role == "time":
            if ctype not in ("numeric", "integer") or (x.drop_nulls().len() and x.drop_nulls().min() < 0):
                raise fail(f"time column '{col}' must be numeric and >= 0")
        elif role == "event":
            v = x.drop_nulls()
            ok = ctype == "integer" or (ctype == "numeric" and bool((v == v.round(0)).all()))
            if not ok or not ((v == 0) | (v == 1)).all():
                raise fail(f"event column '{col}' must be integer 0/1 (1 = event)")
            if ctype == "numeric":
                df = df.with_columns(pl.col(col).cast(pl.Int32))
                cols = [dict(c, type="integer") if c["name"] == col else c for c in cols]
        elif role == "event_type":
            n_levels = len(next(c for c in cols if c["name"] == col).get("levels") or [])
            if ctype != "factor" or n_levels < 3:
                raise fail(f"event_type column '{col}' must be a factor: censoring level first, then 2+ event types")
        elif role == "subject_id":
            if x.null_count():
                raise fail(f"subject_id column '{col}' has {x.null_count()} missing value(s)")
        elif role == "visit":
            if ctype != "factor":
                rtype = {"character": "character", "integer": "integer", "numeric": "numeric",
                         "logical": "logical", "date": "Date", "datetime": "POSIXct"}.get(ctype, ctype)
                raise fail(f"visit column '{col}' must be a factor whose level order is the time order; it is {rtype}")
            if x.null_count():
                raise fail(f"visit column '{col}' has {x.null_count()} missing value(s)")
    if "subject_id" in roles:
        sid, visit = roles["subject_id"], roles.get("visit")
        key = [sid, visit] if visit else [sid]
        n_dup = df.height - df.select(key).unique().height
        if n_dup:
            if visit:
                raise fail(f"subject_id '{sid}' and visit '{visit}': {n_dup} duplicated (subject, visit) row(s); "
                           "each subject has at most one row per visit")
            raise fail(f"subject_id '{sid}': {n_dup} duplicated value(s); without a visit column each subject has one row")
    return df, cols
