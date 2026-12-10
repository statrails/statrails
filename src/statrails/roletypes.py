"""Typed data roles: the named column types a role accepts, and card checks.

A card's analysis roles (outcome, group, exposure, covariate, strata,
variable, person_time) accept
columns of named types. Each type is a predicate on a column's metadata (or a
data signature column), never an R class:

    numeric         numeric or integer storage
    integer_valued  numeric whose non-missing values are all whole numbers
                    (metadata `integer_valued: true`). Not the metadata type
                    `integer`, which means R integer storage.
    factor          a factor
    binary          a factor with exactly 2 levels, a logical, or a numeric
                    column whose values are all 0 or 1 (integer_valued with
                    metadata `min >= 0` and `max <= 1`)
    count           an integer-valued numeric column with `min >= 0`
    ordinal         a factor with 3 or more levels, in their declared order

`min`/`max` are left out of the metadata when a numeric column has no
non-missing value or an infinite one; binary and count then do not apply.
Level counts come from `n_levels` or `levels` (metadata: a list; search
signature: a number).

Roles have default types (ROLE_DEFAULT_TYPES); a card overrides them, or
declares types for a role with no default (`outcome`), in
`data_roles.types: {role: type | [types]}`. runtime/R/common.R mirrors the
predicates on vectors (ROLE_TYPES there); tests/test_roletypes.py checks the
two agree on a shared fixture table.

Column roles (time, event, event_type, subject_id, visit) are marked on the
dataset and have contracts checked when it is prepared, not types.
"""

from __future__ import annotations

from typing import Callable

COLUMN_ROLES = ("time", "event", "event_type", "subject_id", "visit")
# Analysis roles that take one or more columns. `variable` (TK4) holds the
# columns a descriptive tool summarizes; it has no default type.
MULTI_COLUMN_ROLES = ("covariate", "strata", "variable")
# Roles that hold what a question measures (its endpoint). Every other role is
# a predictor or design role (group, exposure, covariate, strata, subject_id,
# visit, and a rate's person_time). search.endpoint_filter_reason uses these.
# `variable` is multi-column: it can take several endpoint columns.
ENDPOINT_ROLES = ("outcome", "time", "event", "event_type", "variable")


def _is_numeric(col: dict) -> bool:
    return col.get("type") in ("numeric", "integer")


def _n_levels(col: dict) -> int | None:
    if col.get("n_levels") is not None:
        return int(col["n_levels"])
    levels = col.get("levels")
    if isinstance(levels, list):
        return len(levels)
    return int(levels) if levels is not None else None


def _whole_in(col: dict, lo: float, hi: float | None) -> bool:
    """Integer-valued numeric with known min >= lo and (if hi) max <= hi."""
    mn, mx = col.get("min"), col.get("max")
    if not (_is_numeric(col) and col.get("integer_valued") and mn is not None and mx is not None):
        return False
    return mn >= lo and (hi is None or mx <= hi)


def _is_binary(col: dict) -> bool:
    if col.get("type") == "factor":
        return _n_levels(col) == 2
    return col.get("type") == "logical" or _whole_in(col, 0, 1)


ROLE_TYPES: dict[str, Callable[[dict], bool]] = {
    "numeric": _is_numeric,
    "integer_valued": lambda col: _is_numeric(col) and bool(col.get("integer_valued")),
    "factor": lambda col: col.get("type") == "factor",
    "binary": _is_binary,
    "count": lambda col: _whole_in(col, 0, None),
    "ordinal": lambda col: col.get("type") == "factor" and (_n_levels(col) or 0) >= 3,
}

TYPE_PHRASES = {
    "numeric": "a numeric column",
    "integer_valued": "an integer-valued numeric column",
    "factor": "a factor",
    "binary": "a binary column (a 2-level factor, a logical, or numeric 0/1)",
    "count": "a count column (whole numbers >= 0)",
    "ordinal": "an ordinal factor (3 or more levels, in their declared order)",
}

ROLE_DEFAULT_TYPES: dict[str, list[str]] = {
    "group": ["factor"],
    "strata": ["factor", "integer_valued"],
    "exposure": ["factor", "numeric"],
    "covariate": ["factor", "numeric"],
    "person_time": ["numeric"],
}


class CardError(ValueError):
    """A tool card that cannot be loaded."""


def _as_list(value) -> list[str]:
    return [value] if isinstance(value, str) else list(value or [])


def card_roles(card: dict) -> list[str]:
    dr = card["data_roles"]
    return list(dr.get("required") or []) + list(dr.get("optional") or [])


def endpoint_roles(card: dict) -> list[str]:
    """The card's endpoint roles (required or optional), in card order."""
    return [r for r in card_roles(card) if r in ENDPOINT_ROLES]


def role_types(card: dict, role: str) -> list[str] | None:
    """The types `role` accepts on this card (card override, else default); None for column roles."""
    if role in COLUMN_ROLES:
        return None
    declared = (card["data_roles"].get("types") or {}).get(role)
    if declared is not None:
        return _as_list(declared)
    return ROLE_DEFAULT_TYPES.get(role)


def type_ok(types: list[str], col: dict) -> bool:
    return any(ROLE_TYPES[t](col) for t in types)


def role_candidates(card: dict, role: str, columns: list[dict]) -> list[str]:
    """Names of the columns `role` can bind on this card.

    A column role gets the column the dataset marks with it. An analysis role
    gets the unmarked columns whose type it accepts (marked columns are never
    offered for analysis roles). Works on dataset metadata columns and search
    signature columns alike.
    """
    types = role_types(card, role)
    if types is None:
        return [c["name"] for c in columns if c.get("role") == role]
    return [c["name"] for c in columns if not c.get("role") and type_ok(types, c)]


def repeated_measures_applies(card: dict, columns: list[dict]) -> bool:
    """The dataset marks a visit column (repeated measurements) and the card doesn't use visit.

    A card with an optional `visit` is eligible; a run of it that leaves
    `visit` unbound is refused by validation.validate_run instead."""
    return any(c.get("role") == "visit" for c in columns) and "visit" not in card_roles(card)


def n_columns_bounds(card: dict, role: str) -> tuple[int, int | None]:
    """(min, max) columns for a multi-column role, from the card's unconditional
    `n_columns` preconditions on that role; (1, None) when it has none."""
    lo, hi = 1, None
    for pc in card.get("preconditions") or []:
        params = pc.get("params") or {}
        if pc.get("check") != "n_columns" or params.get("role") != role or pc.get("applies_when"):
            continue
        if params.get("min") is not None:
            lo = max(lo, int(params["min"]))
        if params.get("max") is not None:
            hi = int(params["max"]) if hi is None else min(hi, int(params["max"]))
    return lo, hi


def describe_types(types: list[str]) -> str:
    """['factor', 'numeric'] -> 'a factor or a numeric column'."""
    return " or ".join(TYPE_PHRASES[t] for t in types)


def check_card(card: dict) -> None:
    """Raise CardError if the card's data roles can't be typed or paired as declared."""
    cid = card.get("id", "<card without id>")
    roles = card_roles(card)
    declared = card["data_roles"].get("types") or {}
    for role, value in declared.items():
        if role not in roles:
            raise CardError(f"Card {cid}: data_roles.types names role '{role}', which the card does not use.")
        if role in COLUMN_ROLES:
            raise CardError(f"Card {cid}: data_roles.types names column role '{role}'; column roles have fixed contracts.")
        names = _as_list(value)
        if not names:
            raise CardError(f"Card {cid}: data_roles.types.{role} is empty.")
        for name in names:
            if name not in ROLE_TYPES:
                raise CardError(
                    f"Card {cid}: unknown role type '{name}' for role '{role}' (known: {', '.join(ROLE_TYPES)})."
                )
    for role in roles:
        if role not in COLUMN_ROLES and role_types(card, role) is None:
            raise CardError(
                f"Card {cid}: role '{role}' has no default type; declare data_roles.types.{role} "
                f"(one of {', '.join(ROLE_TYPES)})."
            )
    if card["data_roles"].get("paired"):
        _check_paired(card, cid)
    if card["data_roles"].get("complete_visit_grid"):
        # TK5: run_request adds the absent subject x visit rows (missing outcome).
        missing = [r for r in ("outcome", "subject_id", "visit") if r not in (card["data_roles"].get("required") or [])]
        if missing:
            raise CardError(f"Card {cid}: data_roles.complete_visit_grid needs required role(s) {', '.join(missing)}.")
    _check_mi(card, cid)
    timeout = card.get("timeout_s")
    if timeout is not None and (isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0):
        raise CardError(f"Card {cid}: timeout_s must be a positive number of seconds.")


def _check_mi(card: dict, cid: str) -> None:
    """The multiple_imputation block (TK5) agrees with na_policy and outputs
    (mirrors check_mi_block in runtime/R/mi.R)."""
    mi_roles = [r for r, actions in (card.get("na_policy") or {}).items()
                if "multiple_imputation" in (actions or [])]
    block = card.get("multiple_imputation")
    if not mi_roles and block is None:
        return
    if block is None:
        raise CardError(f"Card {cid}: na_policy lists multiple_imputation but the card has no multiple_imputation block.")
    if not mi_roles:
        raise CardError(f"Card {cid}: the card has a multiple_imputation block but its na_policy lists it for no role.")
    wrong = [r for r in mi_roles if r not in ("outcome", "covariate")]
    if wrong:
        raise CardError(f"Card {cid}: multiple_imputation is for outcome and covariate roles only; "
                        f"na_policy lists it for {', '.join(wrong)}.")
    if any(block.get(k) is None for k in ("keys", "estimate", "se", "dfcom")):
        raise CardError(f"Card {cid}: the multiple_imputation block needs keys, estimate, se and dfcom.")
    outputs = {o.get("name") for o in card.get("outputs") or []}
    dfcom = block["dfcom"]
    cols = [*block["keys"], block["estimate"], block["se"], *(block.get("constant") or []),
            *([block["back_transform"]["to"]] if block.get("back_transform") else []),
            *([dfcom] if isinstance(dfcom, str) and dfcom != "Inf" else [])]
    missing = [c for c in cols if c not in outputs]
    if missing:
        raise CardError(f"Card {cid}: multiple_imputation names column(s) not in outputs: {', '.join(missing)}.")


def _check_paired(card: dict, cid: str) -> None:
    """data_roles.paired: true needs subject_id + visit (required), a `levels`
    argument, and no analysis role but outcome and (TK4) group."""
    required = list(card["data_roles"].get("required") or [])
    missing = [r for r in ("subject_id", "visit", "outcome") if r not in required]
    if missing:
        raise CardError(f"Card {cid}: data_roles.paired needs required role(s) {', '.join(missing)}.")
    others = [r for r in card_roles(card) if r not in COLUMN_ROLES and r not in ("outcome", "group")]
    if others:
        raise CardError(f"Card {cid}: data_roles.paired allows no analysis role but outcome or group; "
                        f"got {', '.join(others)}.")
    if "levels" not in {a.get("name") for a in card.get("arguments") or []}:
        raise CardError(f"Card {cid}: data_roles.paired needs a 'levels' argument (the two visit levels to pair).")
