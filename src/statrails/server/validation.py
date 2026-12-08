"""Server-side checks on a run_tool call, against the card and dataset metadata.

These run before any job is sent to a worker. They use metadata only;
missing values and preconditions need the data and are checked in R on the
worker.
"""

from __future__ import annotations

COLUMN_ROLES = ("time", "event", "event_type")
MULTI_COLUMN_ROLES = ("covariate", "strata")
NA_ACTIONS = ("refuse", "complete_case")


class ValidationError(Exception):
    def __init__(self, reason: str, messages: list[str]):
        super().__init__("; ".join(messages))
        self.reason = reason
        self.messages = messages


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


def _type_ok(role: str, col: dict) -> tuple[bool, str]:
    t = col.get("type")
    numeric = t in ("numeric", "integer")
    if role == "group":
        return t == "factor", "a factor"
    if role == "strata":
        return t == "factor" or (numeric and bool(col.get("integer_valued"))), "a factor or an integer-valued numeric column"
    if role in ("exposure", "covariate"):
        return t == "factor" or numeric, "a factor or a numeric column"
    return True, ""


ELIGIBLE_CAP = 20


def eligible_columns(card: dict, metadata: dict, cap: int = ELIGIBLE_CAP) -> tuple[dict[str, list[str]], dict[str, int]]:
    """Columns each of the card's roles can bind, by the rules validate_run applies.

    Column roles (time, event, event_type) get the column the dataset marks
    with that role. Analysis roles get the unmarked columns whose type
    passes _type_ok (as search.available_roles, marked columns are not
    offered for analysis roles). The level count is not a filter. Lists are
    capped at `cap`; the second dict has the full counts.
    """
    roles = list(card["data_roles"].get("required") or []) + list(card["data_roles"].get("optional") or [])
    cols = metadata["columns"]
    eligible, counts = {}, {}
    for role in roles:
        if role in COLUMN_ROLES:
            names = [c["name"] for c in cols if c.get("role") == role]
        else:
            names = [c["name"] for c in cols if not c.get("role") and _type_ok(role, c)[0]]
        eligible[role] = names[:cap]
        counts[role] = len(names)
    return eligible, counts


def validate_run(card: dict, metadata: dict, roles: dict | None, args: dict | None, na_action: str | None) -> dict[str, list[str]]:
    """Return normalized roles, or raise ValidationError listing every problem."""
    errors: list[str] = []  # role / column problems
    arg_errors: list[str] = []
    roles_n = normalize_roles(roles)
    required = list(card["data_roles"].get("required") or [])
    optional = list(card["data_roles"].get("optional") or [])
    columns = {c["name"]: c for c in metadata["columns"]}
    role_column = {c["role"]: c["name"] for c in metadata["columns"] if c.get("role")}

    if na_action is not None and na_action not in NA_ACTIONS:
        arg_errors.append(f"na_action must be one of {', '.join(NA_ACTIONS)}; got '{na_action}'.")

    missing = [r for r in required if r not in roles_n]
    if missing:
        errors.append(f"Required role(s) not bound: {', '.join(missing)} (tool needs {', '.join(required)}).")
    unknown = [r for r in roles_n if r not in required + optional]
    if unknown:
        errors.append(
            f"Role(s) not used by {card['id']}: {', '.join(unknown)} "
            f"(allowed: {', '.join(required + optional)})."
        )

    for role, cols in roles_n.items():
        if role in unknown:
            continue
        if len(cols) > 1 and role not in MULTI_COLUMN_ROLES:
            errors.append(f"Role '{role}' takes exactly one column; got {', '.join(cols)}.")
        for name in cols:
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
            ok, want = _type_ok(role, col)
            if not ok:
                errors.append(f"Role '{role}' needs {want}; column '{name}' is {_type_label(col)}.")

    specs = {a["name"]: a for a in card.get("arguments") or []}
    unknown_args = [a for a in (args or {}) if a not in specs]
    if unknown_args:
        arg_errors.append(f"Unknown argument(s) for {card['id']}: {', '.join(unknown_args)} (allowed: {', '.join(specs) or 'none'}).")
    for name, spec in specs.items():
        if spec.get("required") and (args or {}).get(name) is None:
            arg_errors.append(f"Argument '{name}' is required: {' '.join(str(spec.get('doc', '')).split())}")

    if errors or arg_errors:
        raise ValidationError("invalid_roles" if errors else "invalid_arguments", errors + arg_errors)
    return roles_n
