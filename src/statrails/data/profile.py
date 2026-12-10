"""What a person should still review in a prepared dataset.

Used by `statrails data` (role hints, "needs a person", derived-column
cross-tabs) and by the worker's answer to the MCP tool `profile_dataset`.

`profile()` output goes to the server, so it holds aggregates only:
  - identifiers and free text: missing and distinct counts, never a value;
  - category counts and cross-tab cells below SMALL_CELL shown as "<5";
  - numbers: a 5-number summary, none under MIN_SUMMARY_ROWS values;
  - cross-tabs and code lists only where values repeat (see _repeats).
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING

import polars as pl

from statrails.data.contract import ID_NAME_PATTERN, is_id_like

if TYPE_CHECKING:  # engine imports derive_check from here
    from statrails.data.engine import PreparedDataset

SMALL_CELL = 5  # counts below this are shown as "<5"
MIN_SUMMARY_ROWS = 2 * SMALL_CELL  # fewer values than this: a summary would be the values
MAX_COUNTED_LEVELS = 50  # the same cap as metadata
MAX_COLUMNS = 50  # columns listed when none are asked for (as describe_dataset)
MAX_FINDINGS = 100
CROSSTAB_MAX = 20  # cross-tab a derived column when it and its inputs have at most this many values
CROSSTAB_ROWS = 50  # ... and the profile sends at most this many cells
SPLIT_MAX = 20  # a column that tells a subject's rows apart has at most this many values
CODE_MAX = 10  # a number column with at most this many values may hold category codes
DATE_SHARE = 0.9

ROLE_HINTS = {  # role -> column-name patterns (case-insensitive), first match wins
    "subject_id": r"usubjid|subjid|subj|subject|patient|^id$",
    "time": r"^aval$|^time$|^days?$|^months?$|^futime$|^etime$|^os_?time$|^pfs_?time$",
    "event": r"^cnsr$|^event$|^status$|^death$|^dead$|^died$",
    "visit": r"^avisit$|^visit$|^avisitn$|^week$",
}
CENSOR_NAME = r"cnsr|censor"
SPLIT_NAME = r"param|visit|^week$"
NUMBER_SENTINELS = (-999, -99, 999, 9999)
TEXT_SENTINELS = ("", ".", "NA")
DATE_FORMATS = (  # (pattern of a value, SQL that reads the column)
    (r"^\d{4}-\d{2}-\d{2}$", "DATE({})"),
    (r"^\d{1,2}/\d{1,2}/\d{4}$", "DATE({}, '%m/%d/%Y')"),
)


def role_suggestions(df: pl.DataFrame) -> dict[str, str]:
    out: dict[str, str] = {}
    for role, pattern in ROLE_HINTS.items():
        for name in df.columns:
            if re.search(pattern, name, re.IGNORECASE) and name not in out.values():
                out[role] = name
                break
    return out


def yaml_scalar(value) -> str:
    """A YAML-safe scalar: JSON strings are valid YAML and never read as booleans."""
    return json.dumps(value, ensure_ascii=False)


def fmt_table(df: pl.DataFrame) -> list[str]:
    cols = [[str(c)] + ["NA" if v is None else str(v) for v in df.get_column(c).to_list()] for c in df.columns]
    widths = [max(map(len, c)) for c in cols]
    return ["  ".join(c[i].ljust(w) for c, w in zip(cols, widths)).rstrip() for i in range(df.height + 1)]


def derive_report(col: str, expr: str, inputs: pl.DataFrame, result: pl.Series) -> list[str]:
    """The `data check` text for one derived column (local only, nothing hidden)."""
    lines = [f"{col} = {expr}"]
    out = result.alias(col if col not in inputs.columns else f"{col} (new)")
    frame = inputs.with_columns(out)
    small = all(frame.get_column(c).n_unique() <= CROSSTAB_MAX for c in frame.columns)
    if inputs.width and small:
        tab = frame.group_by(frame.columns).len("n").sort(frame.columns, nulls_last=True)
        lines += fmt_table(tab)
    else:
        if result.dtype.is_numeric() or result.dtype.is_temporal():
            lines.append(f"range {result.min()} to {result.max()}; {result.null_count()} missing")
        else:
            lines.append(f"{result.n_unique()} distinct values; {result.null_count()} missing")
        lines += fmt_table(frame.head(5))
    return lines


def needs_person(p: PreparedDataset) -> list[str]:
    meta = p.metadata
    out = []
    inferred = [c["name"] for c in meta["columns"] if c.get("levels_source") == "inferred"]
    if inferred:
        out.append(f"check the level order of {', '.join(inferred)} (inferred, sorted); set it with a `levels:` step")
    if not any(c.get("role") for c in meta["columns"]):
        out.append("no column_roles: mark time/event, subject_id, visit as they apply")
    unlabelled = [c["name"] for c in meta["columns"] if not c.get("label")]
    if unlabelled and len(unlabelled) <= 10:
        out.append(f"no label: {', '.join(unlabelled)} (optional `labels:`)")
    elif unlabelled:
        out.append(f"{len(unlabelled)} columns have no label (optional `labels:`)")
    if meta.get("status_note"):
        out.append(f"{meta['status_note']}: review the change")
    out.append(f"then: statrails data confirm {p.id}")
    return out


# ------------------------------------------------------------ what may be shown


def _is_text(s: pl.Series) -> bool:
    return s.dtype == pl.String or isinstance(s.dtype, (pl.Categorical, pl.Enum))


def _hidden(name: str, s: pl.Series, subject: str | None) -> bool:
    """True when no value of this column may be shown: an identifier or free
    text. The more-than-half-distinct rule applies to text only (nearly every
    measured number is distinct)."""
    if name == subject or re.search(ROLE_HINTS["subject_id"], name, re.IGNORECASE):
        return True
    if _is_text(s):
        return is_id_like(name, s.cast(pl.String))
    return bool(ID_NAME_PATTERN.search(name))


def _repeats(s: pl.Series) -> bool:
    """Values recur often enough that listing them is not listing rows."""
    v = s.drop_nulls()
    return v.n_unique() <= max(2, v.len() // SMALL_CELL)


def _count(n: int):
    return n if n >= SMALL_CELL else f"<{SMALL_CELL}"


def _plain(v):
    """A JSON value: whole floats as ints, anything exotic as text."""
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            return str(v)
        return int(v) if v.is_integer() and abs(v) < 2**53 else v
    return v if v is None or isinstance(v, (bool, int, str)) else str(v)


# ------------------------------------------------------------ derive checks


def derive_check(col: str, expr: str, inputs: pl.DataFrame, result: pl.Series, subject: str | None = None) -> dict:
    """Aggregates of one derived column, stored in recipe.json when the dataset
    is built, so profiling never re-runs the recipe. Stored unsuppressed (the
    file stays on the worker); profile() suppresses small cells."""
    out: dict = {"column": col, "expr": expr, "inputs": list(inputs.columns)}
    try:
        name = col if col not in inputs.columns else f"{col} (new)"
        frame = inputs.with_columns(result.alias(name))
        out["n_distinct"] = result.drop_nulls().n_unique()
        out["n_missing"] = result.null_count()
        names = frame.columns
        series = [frame.get_column(c) for c in names]
        shown = not any(_hidden(n if n != name else col, s, subject) for n, s in zip(names, series))
        if inputs.width and shown and all(s.n_unique() <= CROSSTAB_MAX and _repeats(s) for s in series):
            tab = frame.group_by(names).len("__statrails_n").sort(names, nulls_last=True)
            if tab.height <= CROSSTAB_ROWS:
                out["names"] = names
                out["cells"] = [[_plain(v) for v in row] for row in tab.iter_rows()]
        elif (result.dtype.is_numeric() and not _hidden(col, result, subject)
              and result.len() - result.null_count() >= MIN_SUMMARY_ROWS):
            out["range"] = [_plain(result.min()), _plain(result.max())]
    except Exception:  # a type that cannot be grouped must not fail the build
        pass
    return out


def _derived(checks: list[dict]) -> list[dict]:
    out = []
    for c in checks:
        item = {k: c[k] for k in ("column", "expr", "n_distinct", "n_missing", "range") if k in c}
        if "cells" in c:
            key = "n" if "n" not in c["names"] else "n_rows"
            item["crosstab"] = [{**dict(zip(c["names"], row[:-1])), key: _count(row[-1])} for row in c["cells"]]
        out.append(item)
    return out


# ------------------------------------------------------------ column summaries


def _summary(col: dict, contract_col: dict, s: pl.Series, subject: str | None) -> dict:
    values = s.drop_nulls()
    out = {"name": col["name"], "type": col["type"]}
    if col.get("role"):
        out["role"] = col["role"]
    out["n_missing"] = s.null_count()
    out["n_distinct"] = values.n_unique()
    if col.get("levels_source"):
        out["levels_source"] = col["levels_source"]
    if col["type"] == "character" or _hidden(col["name"], s, subject):
        return out
    if col["type"] in ("factor", "logical"):
        levels = contract_col.get("levels") if col["type"] == "factor" else [False, True]
        if len(levels) > MAX_COUNTED_LEVELS:
            out["levels_truncated"] = True
        else:
            n = dict(values.value_counts().iter_rows())
            out["counts"] = {str(lv).lower() if isinstance(lv, bool) else lv: _count(n.get(lv, 0)) for lv in levels}
    elif col["type"] in ("numeric", "integer") and values.len() >= MIN_SUMMARY_ROWS:
        qs = [values.min(), *(values.quantile(q, "linear") for q in (0.25, 0.5, 0.75)), values.max()]
        out["quantiles"] = [_plain(float(q)) for q in qs]
    return out


# ------------------------------------------------------------------ findings


def _key(name: str) -> str:
    """A column name as a YAML mapping key."""
    plain = re.fullmatch(r"[A-Za-z_]\w*", name) and name.lower() not in ("y", "n", "yes", "no", "on", "off",
                                                                       "true", "false", "null")
    return name if plain else yaml_scalar(name)


def _sql_name(name: str) -> str:
    return name if re.fullmatch(r"[A-Za-z_]\w*", name) else '"' + name.replace('"', '""') + '"'


def _sql_value(v) -> str:
    return "'" + v.replace("'", "''") + "'" if isinstance(v, str) else str(_plain(v))


def _derive_step(col: str, expr: str) -> str:
    return f"- derive: {{{_key(col)}: {yaml_scalar(expr)}}}"


def _roles_line(roles: dict[str, str]) -> str:
    return "column_roles: {" + ", ".join(f"{r}: {_key(c)}" for r, c in roles.items()) + "}"


def _finding(kind: str, columns: list[str], message: str, suggestion: str | None = None) -> dict:
    out = {"kind": kind, "columns": columns, "message": message}
    if suggestion:
        out["suggestion"] = suggestion
    return out


def _coding(s: pl.Series) -> set | None:
    """{0, 1} or {1, 2} when a number column holds exactly such a coding."""
    if not s.dtype.is_numeric():
        return None
    values = set(s.drop_nulls().unique().to_list())
    return next((c for c in ({0, 1}, {1, 2}) if values == c), None)


def _event_from(name: str, coding: set) -> str | None:
    """SQL giving 0/1 (1 = event) from a coded column, or None if it already is."""
    col = _sql_name(name)
    censor = re.search(CENSOR_NAME, name, re.IGNORECASE)
    if coding == {0, 1}:
        return f"1 - {col}" if censor else None
    event, other = (1, 2) if censor else (2, 1)
    return f"CASE WHEN {col} = {event} THEN 1 WHEN {col} = {other} THEN 0 END"


def _event_findings(df: pl.DataFrame, roles: dict[str, str], read_by_derive: set[str]) -> list[dict]:
    out = []
    for name in df.columns:
        censor = re.search(CENSOR_NAME, name, re.IGNORECASE)
        if not (censor or re.search(ROLE_HINTS["event"], name, re.IGNORECASE)):
            continue
        coding = _coding(df.get_column(name))
        # Already dealt with: another column is the event, or a derive reads this one.
        if coding is None or name in read_by_derive or roles.get("event") not in (None, name):
            continue
        expr = _event_from(name, coding)
        if expr is None:
            if roles.get("event") != name:
                out.append(_finding("event_coding", [name], f"{name} holds 0/1. If 1 means the event happened, "
                                    "mark it as the event column.", _roles_line({"event": name})))
            continue
        if censor:
            message = (f"{name} looks like a censoring flag, so it is inverted: StatRails needs 1 = event. "
                       "Check the coding in the data's documentation before using this.")
        else:
            message = (f"{name} holds 1/2. StatRails needs 0/1 with 1 = event; the suggestion takes 2 as the event, "
                       "so check the coding first.")
        out.append(_finding("event_coding", [name], message,
                            _derive_step("event", expr) + "\n" + _roles_line({"event": "event"})))
    return out


def _duplicate_findings(df: pl.DataFrame, types: dict[str, str], levels: dict[str, list],
                        roles: dict[str, str]) -> list[dict]:
    sid = roles.get("subject_id") or role_suggestions(df).get("subject_id")
    if not sid or roles.get("visit"):  # with a visit role, preparation already checked uniqueness
        return []
    s = df.get_column(sid).drop_nulls()
    if s.len() == s.n_unique():
        return []
    splitters = []
    for name in df.columns:
        x = df.get_column(name)
        coded = types[name] in ("integer", "numeric") and re.search(SPLIT_NAME, name, re.IGNORECASE)
        if name == sid or not (types[name] == "factor" or coded) or _hidden(name, x, sid):
            continue
        if 1 < x.n_unique() <= SPLIT_MAX and df.select([sid, name]).n_unique() == df.height:
            splitters.append(name)
    if not splitters:
        return [_finding("duplicate_subject", [sid], f"{sid} repeats, and no single column tells a subject's rows "
                         "apart. A subject_id role needs one row per subject, or per subject and visit.")]
    name = next((c for c in splitters if re.search(SPLIT_NAME, c, re.IGNORECASE)), splitters[0])
    values = df.get_column(name).drop_nulls().unique().sort().to_list()
    if name in levels:  # level order, without unused levels (a filter on one would keep no rows)
        values = [v for v in levels[name] if v in set(values)]
    listed = ", ".join(str(_plain(v)) for v in values)
    if re.search(r"visit|^week$", name, re.IGNORECASE):
        order = "" if types[name] == "factor" else (
            f"- levels: {{{_key(name)}: [{', '.join(yaml_scalar(str(_plain(v))) for v in values)}]}}\n")
        suggestion = order + _roles_line({"subject_id": sid, "visit": name})
        message = f"{sid} repeats once per {name} ({listed}): repeated measures. Mark {name} as the visit column."
    else:
        suggestion = f"- filter: {yaml_scalar(f'{_sql_name(name)} = {_sql_value(values[0])}')}"
        message = (f"{sid} repeats once per {name} ({listed}). Make one view per value you analyse "
                   "(`from:` this dataset, with a filter step).")
    return [_finding("duplicate_subject", [sid, name], message, suggestion)]


def _column_findings(name: str, ctype: str, s: pl.Series, role: str | None, subject: str | None,
                     levels: list | None, levels_source: str | None) -> list[dict]:
    values = s.drop_nulls()
    drop = f"- drop: [{_key(name)}]"
    if values.len() == 0:
        return [_finding("all_missing", [name], f"{name} has no values.", drop)]
    out = []
    n_distinct = values.n_unique()
    if n_distinct == 1 and not s.null_count() and s.len() > 1 and not role:
        out.append(_finding("constant", [name], f"{name} holds one value in every row.", drop))
    hidden = _hidden(name, s, subject)

    found: list = []
    if ctype in ("numeric", "integer") and not hidden:
        found = [v for v in NUMBER_SENTINELS if (values == v).any()]
        n = int(values.cast(pl.Float64).is_in([float(v) for v in found]).sum()) if found else 0
    elif ctype in ("character", "factor") and not hidden:
        text = values.cast(pl.String).str.strip_chars()
        hit = text.is_in(list(TEXT_SENTINELS))
        found = values.cast(pl.String).filter(hit).unique().sort().to_list()  # as stored, for na_values
        n = int(hit.sum())
    if found:
        listed = ", ".join(yaml_scalar(v) for v in found)
        out.append(_finding("sentinel", [name], f"{name} holds {listed} in {_count(n)} row(s), which often stands "
                            "for a missing value.", f"- na_values: {{{_key(name)}: [{listed}]}}"))

    if ctype in ("character", "factor"):
        text = values.cast(pl.String)
        text = text.filter(~text.str.strip_chars().is_in(list(TEXT_SENTINELS)))
        for pattern, sql in DATE_FORMATS:
            if text.len() and int(text.str.contains(pattern).sum()) / text.len() >= DATE_SHARE:
                new = f"{name}_date"
                out.append(_finding("date_text", [name], f"{name} holds dates written as text. Convert it; for a "
                                    "duration use DATEDIFF('day', start, end).",
                                    _derive_step(new, sql.format(_sql_name(name)))))
                break

    is_event_like = re.search(ROLE_HINTS["event"], name, re.IGNORECASE) or re.search(CENSOR_NAME, name, re.IGNORECASE)
    if (ctype in ("integer", "numeric") and not role and not hidden and not found and not is_event_like
            and 1 < n_distinct <= CODE_MAX and _repeats(s) and bool((values == values.round(0)).all())):
        codes = values.unique().sort().to_list()
        labels = [f"label {_plain(v)}" for v in codes]
        case = " ".join(f"WHEN {_sql_name(name)} = {_sql_value(v)} THEN '{lb}'" for v, lb in zip(codes, labels))
        new = f"{name}_cat"
        out.append(_finding(
            "coded_numeric", [name],
            f"{name} takes only {n_distinct} whole values. If they are category codes, recode them (replace the "
            "placeholder labels); if they are counts or scores, leave it.",
            _derive_step(new, f"CASE {case} END") + "\n"
            f"- levels: {{{_key(new)}: [{', '.join(yaml_scalar(lb) for lb in labels)}]}}"))

    if ctype == "factor" and levels_source == "inferred" and levels:
        if not hidden:
            listed = ", ".join(yaml_scalar(v) for v in levels)
            out.append(_finding("inferred_levels", [name], f"The level order of {name} was guessed (sorted); the "
                                "first level is the reference.", f"- levels: {{{_key(name)}: [{listed}]}}"))

    if (role == "time" or re.search(ROLE_HINTS["time"], name, re.IGNORECASE)) and values.dtype.is_numeric():
        if values.min() < 0:
            out.append(_finding("time_negative", [name], f"{name} looks like a time but has negative values; check "
                                "how it was computed. A time column must be >= 0."))
    return out


def _role_finding(df: pl.DataFrame, types: dict[str, str]) -> dict | None:
    """Roles to set when none are, keeping only those the data can satisfy."""
    hints = role_suggestions(df)
    roles: dict[str, str] = {}
    steps: list[str] = []
    time = hints.get("time")
    if time and types[time] in ("numeric", "integer") and not (df.get_column(time).drop_nulls() < 0).any():
        roles["time"] = time
    event = next((c for c in df.columns if re.search(CENSOR_NAME, c, re.IGNORECASE)), hints.get("event"))
    coding = _coding(df.get_column(event)) if event else None
    if coding:
        expr = _event_from(event, coding)
        if expr:
            steps.append(_derive_step("event", expr))
        roles["event"] = "event" if expr else event
    sid, visit = hints.get("subject_id"), hints.get("visit")
    if sid and not df.get_column(sid).null_count():
        if df.get_column(sid).n_unique() == df.height:
            roles = {"subject_id": sid, **roles}
        elif (visit and types[visit] == "factor" and not df.get_column(visit).null_count()
              and df.select([sid, visit]).n_unique() == df.height):
            roles = {"subject_id": sid, "visit": visit, **roles}
    if not roles:
        return None
    return _finding("role_suggestion", [c for c in roles.values() if c in df.columns],
                    "No column roles are set. These are guesses from the column names; check each one.",
                    "\n".join([*steps, _roles_line(roles)]))


def findings(df: pl.DataFrame, metadata: dict, contract: dict, derive_checks: list[dict]) -> list[dict]:
    """Everything worth a person's attention, dataset-wide checks first."""
    if not df.height:  # n_rows says it all; every column would be "all missing"
        return []
    cols = {c["name"]: c for c in metadata["columns"]}
    types = {n: c["type"] for n, c in cols.items()}
    levels = {c["name"]: c.get("levels") for c in contract["columns"] if c["type"] == "factor"}
    roles = {c["role"]: c["name"] for c in metadata["columns"] if c.get("role")}
    subject = roles.get("subject_id")
    read_by_derive = {n for c in derive_checks for n in c.get("inputs", [])}
    out = []
    if not roles:
        suggestion = _role_finding(df, types)
        if suggestion:
            out.append(suggestion)
    out += _event_findings(df, roles, read_by_derive)
    out += _duplicate_findings(df, types, levels, roles)
    for name in df.columns:
        out += _column_findings(name, types[name], df.get_column(name), cols[name].get("role"), subject,
                                levels.get(name), cols[name].get("levels_source"))
    return out


# ------------------------------------------------------------------- profile


def profile(p: PreparedDataset, columns: list[str] | None = None) -> dict:
    """The `profile_dataset` answer for a prepared dataset. Reads data.parquet
    and recipe.json from the cache; never the source, and writes nothing."""
    recipe = json.loads((p.out_dir / "recipe.json").read_text(encoding="utf-8"))
    if recipe.get("recipe_hash") != p.recipe_hash:
        return {"status": "error", "reason": "dataset_changed",
                "message": f"Dataset '{p.id}' was prepared again since this worker started (its datasets file or "
                           "source changed). Restart the worker, then profile it again."}
    df = pl.read_parquet(p.data_path)
    meta = p.metadata
    contract_cols = {c["name"]: c for c in p.contract["columns"]}
    roles = {c["role"]: c["name"] for c in meta["columns"] if c.get("role")}
    checks = recipe.get("derive_checks") or []
    found = findings(df, meta, p.contract, checks)

    notes, unknown = [], []
    if columns:
        by_name = {c["name"]: c for c in meta["columns"]}
        listed = [by_name[n] for n in columns if n in by_name]
        unknown = [n for n in columns if n not in by_name]
        found = [f for f in found if set(f["columns"]) & set(columns)]
        checks = [c for c in checks if c["column"] in columns]
    else:
        listed = sorted(meta["columns"], key=lambda c: not c.get("role")) if len(meta["columns"]) > MAX_COLUMNS \
            else meta["columns"]
        if len(listed) > MAX_COLUMNS:
            notes.append(f"{p.id} has {len(listed)} columns; {MAX_COLUMNS} are summarised (role columns first). "
                         "Pass `columns` (exact names) to see others.")
            listed = listed[:MAX_COLUMNS]
    if len(found) > MAX_FINDINGS:
        notes.append(f"{len(found)} findings; the first {MAX_FINDINGS} are shown. Pass `columns` to see the rest.")
        found = found[:MAX_FINDINGS]

    out = {"status": "ok", "dataset_id": p.id, "dataset_status": meta.get("status")}
    if meta.get("status_note"):
        out["status_note"] = meta["status_note"]
    subject = roles.get("subject_id")
    out.update({
        "n_rows": meta["n_rows"],
        "columns": [_summary(c, contract_cols[c["name"]], df.get_column(c["name"]), subject) for c in listed],
        "findings": found,
        "review": needs_person(p) if meta.get("status") == "draft" else [],
        "derived": _derived(checks),
        "next_steps": (
            "Nothing was changed. Propose edits to the person: suggestion lines starting with '- ' are steps (under "
            f"`steps:` of '{p.id}'), other lines are keys of its entry. They edit the datasets file, run "
            f"`statrails data check {p.id}` and `statrails data confirm {p.id}`, then restart the worker."),
    })
    if unknown:
        out["unknown"] = unknown
    if notes:
        out["message"] = " ".join(notes)
    return out
