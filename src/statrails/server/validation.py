"""Server-side checks on a run_tool call, against the card and dataset metadata.

These run before any job is sent to a worker. They use metadata only;
missing values and preconditions need the data and are checked in R on the
worker.
"""

from __future__ import annotations

from statrails.roletypes import (
    COLUMN_ROLES,
    MULTI_COLUMN_ROLES,
    card_roles,
    describe_types,
    repeated_measures_applies,
    role_candidates,
    role_types,
    type_ok,
)

NA_ACTIONS = (
    "refuse", "complete_case",
    "available_case",  # TK4: keep missing values in roles whose na_policy lists it
    "multiple_imputation",  # TK5: impute (mice) roles whose na_policy lists it, pool with Rubin's rules
)
NA_OPTION_KEYS = ("m", "seed", "auxiliary")


def available_case_roles(card: dict) -> list[str]:
    """Roles whose na_policy lists available_case."""
    return [r for r, actions in (card.get("na_policy") or {}).items() if "available_case" in (actions or [])]


class ValidationError(Exception):
    def __init__(self, reason: str, messages: list[str], extra: dict | None = None):
        super().__init__("; ".join(messages))
        self.reason = reason
        self.messages = messages
        self.extra = extra or {}


def normalize_roles(roles: dict | None) -> dict[str, list[str]]:
    out = {}
    for role, value in (roles or {}).items():
        cols = [value] if isinstance(value, str) else list(value or [])
        if cols:
            out[role] = [str(c) for c in cols]
    return out


def _type_label(col: dict) -> str:
    t = col.get("type")
    if t in ("numeric", "integer"):
        return f"{t} ({'integer-valued' if col.get('integer_valued') else 'not integer-valued'})"
    return str(t)


def _type_ok(card: dict, role: str, col: dict) -> tuple[bool, str]:
    """Whether `col` can be bound to analysis role `role` on this card, and what the role needs."""
    types = role_types(card, role)
    if types is None:  # column roles: checked against the dataset's marks instead
        return True, ""
    return type_ok(types, col), describe_types(types)


ELIGIBLE_CAP = 20


def eligible_columns(card: dict, metadata: dict, cap: int = ELIGIBLE_CAP) -> tuple[dict[str, list[str]], dict[str, int]]:
    """Columns each of the card's roles can bind, by the rules validate_run applies.

    Column roles get the column the dataset marks with that role. Analysis
    roles get the unmarked columns whose type the role accepts on this card
    (roletypes). The level count is not a filter. Lists are capped at `cap`;
    the second dict has the full counts.
    """
    eligible, counts = {}, {}
    for role in card_roles(card):
        names = role_candidates(card, role, metadata["columns"])
        eligible[role] = names[:cap]
        counts[role] = len(names)
    return eligible, counts


def _repeated_measures_error(card: dict, metadata: dict, alternatives: list[str] | None) -> ValidationError:
    visit = next(c["name"] for c in metadata["columns"] if c.get("role") == "visit")
    msg = (
        f"Dataset '{metadata['id']}' marks '{visit}' as its visit column (repeated measurements per subject), "
        f"and {card['id']} assumes one row per subject."
    )
    if alternatives:
        msg += f" Use a tool that takes the visit role: {', '.join(alternatives)}."
    else:
        msg += " No tool for repeated measurements is available; register a dataset with one row per subject (e.g. one visit)."
    return ValidationError("repeated_measures", [msg], {"alternatives": list(alternatives or [])})


def _levels_errors(card: dict, metadata: dict, roles_n: dict, args: dict) -> list[str]:
    """Checks the paired card's `levels` argument against the bound visit column's levels."""
    visit = (roles_n.get("visit") or [None])[0]
    col = next((c for c in metadata["columns"] if c["name"] == visit), None)
    if col is None or col.get("role") != "visit":
        return []  # reported as a role error
    known = col.get("levels")
    n_levels = col.get("n_levels", len(known) if known is not None else None)
    value = args.get("levels")
    if value is None:
        if n_levels == 2:
            return []
        shown = f" ({', '.join(map(str, known))})" if known else ""
        return [f"Argument 'levels' is required: visit column '{visit}' has {n_levels} levels{shown}; "
                f"pass the two to pair, earlier first."]
    lv = [value] if isinstance(value, str) else list(value)
    if len(lv) != 2 or len(set(map(str, lv))) != 2:
        return [f"Argument 'levels' must name two different levels of '{visit}'; got {lv}."]
    if known is None:  # level list truncated in metadata; R checks membership
        return []
    known_s = [str(k) for k in known]
    bad = [str(v) for v in lv if str(v) not in known_s]
    if bad:
        return [f"Argument 'levels': {', '.join(repr(b) for b in bad)} not a level of visit column '{visit}' "
                f"(levels: {', '.join(known_s)})."]
    if known_s.index(str(lv[0])) > known_s.index(str(lv[1])):
        return [f"Argument 'levels' must be in the visit order of '{visit}' (earlier first: "
                f"{', '.join(known_s)}); got {lv[0]}, {lv[1]}."]
    return []


def _na_options_errors(na_options: dict | None, na_action: str | None, metadata: dict,
                       roles_n: dict[str, list[str]]) -> list[str]:
    """Checks on na_options (TK5): only with multiple_imputation; m, seed, auxiliary."""
    if na_options is None:
        return []
    if na_action != "multiple_imputation":
        return ["na_options apply only with na_action = 'multiple_imputation'."]
    if not isinstance(na_options, dict):
        return ["na_options must be an object with optional keys m, seed and auxiliary."]
    errors = []
    unknown = [k for k in na_options if k not in NA_OPTION_KEYS]
    if unknown:
        errors.append(f"Unknown na_options: {', '.join(unknown)} (allowed: {', '.join(NA_OPTION_KEYS)}).")
    m = na_options.get("m")
    if m is not None and (isinstance(m, bool) or not isinstance(m, int) or not 2 <= m <= 200):
        errors.append("na_options.m must be a whole number from 2 to 200.")
    seed = na_options.get("seed")
    if seed is not None and (isinstance(seed, bool) or not isinstance(seed, int) or abs(seed) > 2**31 - 1):
        errors.append("na_options.seed must be a whole number (a 32-bit integer).")
    aux = na_options.get("auxiliary")
    if aux is not None:
        if isinstance(aux, str):
            aux = [aux]
        if not isinstance(aux, list) or not all(isinstance(a, str) for a in aux):
            errors.append("na_options.auxiliary must be a list of column names.")
        else:
            names = {c["name"] for c in metadata["columns"]}
            bound = {c for cols in roles_n.values() for c in cols}
            unknown_cols = [a for a in aux if a not in names]
            if unknown_cols:
                errors.append(f"na_options.auxiliary column(s) not in dataset '{metadata['id']}': {', '.join(unknown_cols)}.")
            dup = [a for a in aux if a in bound]
            if dup:
                errors.append(f"na_options.auxiliary column(s) {', '.join(dup)} are bound to a role; auxiliary "
                              "columns are extra imputation predictors only.")
    return errors


def validate_run(card: dict, metadata: dict, roles: dict | None, args: dict | None, na_action: str | None,
                 alternatives: list[str] | None = None, na_options: dict | None = None) -> dict[str, list[str]]:
    """Return normalized roles, or raise ValidationError listing every problem.

    `alternatives` names the tools to suggest when the repeated_measures guard
    refuses the run (tools that take the visit role).
    """
    if repeated_measures_applies(card, metadata["columns"]):
        raise _repeated_measures_error(card, metadata, alternatives)

    errors: list[str] = []  # role / column problems
    arg_errors: list[str] = []
    roles_n = normalize_roles(roles)
    # A card with an optional visit role, on a dataset that marks a visit
    # column, must bind it: otherwise visits would be pooled silently (TK4).
    if (any(c.get("role") == "visit" for c in metadata["columns"])
            and "visit" in (card["data_roles"].get("optional") or []) and "visit" not in roles_n):
        visit = next(c["name"] for c in metadata["columns"] if c.get("role") == "visit")
        raise ValidationError("repeated_measures", [
            f"Dataset '{metadata['id']}' marks '{visit}' as its visit column (repeated measurements per subject). "
            f"Bind the visit role to '{visit}' so {card['id']} reports per-visit results; it does not pool visits."
        ], {"alternatives": list(alternatives or [])})
    used = card_roles(card)
    required = list(card["data_roles"].get("required") or [])
    columns = {c["name"]: c for c in metadata["columns"]}
    role_column = {c["role"]: c["name"] for c in metadata["columns"] if c.get("role")}

    if na_action is not None and na_action not in NA_ACTIONS:
        arg_errors.append(f"na_action must be one of {', '.join(NA_ACTIONS)}; got '{na_action}'.")
    elif na_action == "available_case" and not available_case_roles(card):
        arg_errors.append(f"na_action 'available_case' is not available for {card['id']}: its na_policy lists it "
                          f"for no role. Use 'refuse' or 'complete_case'.")

    missing = [r for r in required if r not in roles_n]
    if missing:
        errors.append(f"Required role(s) not bound: {', '.join(missing)} (tool needs {', '.join(required)}).")
    unknown = [r for r in roles_n if r not in used]
    if unknown:
        errors.append(
            f"Role(s) not used by {card['id']}: {', '.join(unknown)} "
            f"(allowed: {', '.join(used)})."
        )

    bound_to: dict[str, list[str]] = {}
    for role, cols in roles_n.items():
        if role in unknown:
            continue
        if len(cols) > 1 and role not in MULTI_COLUMN_ROLES:
            errors.append(f"Role '{role}' takes exactly one column; got {', '.join(cols)}.")
        for name in cols:
            bound_to.setdefault(name, []).append(role)
            col = columns.get(name)
            if col is None:
                errors.append(f"Column '{name}' (role '{role}') is not in dataset '{metadata['id']}'.")
                continue
            if role in COLUMN_ROLES:
                if col.get("role") != role:
                    marked = role_column.get(role)
                    hint = f"the dataset's {role} column is '{marked}'" if marked else f"the dataset has no {role} column"
                    errors.append(
                        f"Role '{role}' must be bound to the column the dataset marks as {role}; "
                        f"'{name}' is not ({hint})."
                    )
                continue
            ok, want = _type_ok(card, role, col)
            if not ok:
                errors.append(f"Role '{role}' needs {want}; column '{name}' is {_type_label(col)}.")
    for name, bound_roles in bound_to.items():
        if len(bound_roles) > 1:
            errors.append(
                f"Column '{name}' is bound to more than one role ({', '.join(bound_roles)}); "
                f"bind each column to one role."
            )

    specs = {a["name"]: a for a in card.get("arguments") or []}
    unknown_args = [a for a in (args or {}) if a not in specs]
    if unknown_args:
        arg_errors.append(f"Unknown argument(s) for {card['id']}: {', '.join(unknown_args)} (allowed: {', '.join(specs) or 'none'}).")
    for name, spec in specs.items():
        if spec.get("required") and (args or {}).get(name) is None:
            arg_errors.append(f"Argument '{name}' is required: {' '.join(str(spec.get('doc', '')).split())}")
    if card["data_roles"].get("paired") and not errors:
        arg_errors.extend(_levels_errors(card, metadata, roles_n, args or {}))
    arg_errors.extend(_na_options_errors(na_options, na_action, metadata, roles_n))

    if errors or arg_errors:
        raise ValidationError("invalid_roles" if errors else "invalid_arguments", errors + arg_errors)
    return roles_n
