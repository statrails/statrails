"""`statrails data ...`: register, check, confirm, list and export datasets.

  statrails data init FILE [--id ID]     append a draft entry for a data file
  statrails data check [ID...]           prepare afresh and show what to review
  statrails data confirm ID [--by NAME]  record that a person checked the registration
  statrails data list                    id, status, rows, columns, source
  statrails data export ID DIR           copy data.parquet + contract.json (for script.R)

Every command takes --datasets FILE (default: $STATRAILS_DATASETS, then
~/.statrails/datasets.yaml if it exists, then the shipped demo file; `init`
creates ~/.statrails/datasets.yaml when neither is given). See
docs/data-registration.md.
"""

from __future__ import annotations

import getpass
import json
import os
import re
import shutil
import sys
from pathlib import Path

import polars as pl
import yaml

from statrails.data import confirm, engine
from statrails.data.contract import ContractError
from statrails.data.infer import infer_levels
from statrails.data.roles import RoleError
from statrails.data.sources import SourceError, read_data_file, read_parquet_levels
from statrails.data.spec import FILE_FORMATS, SpecError, load_specs, r_package_versions, recipe_hash
from statrails.data.steps import StepError
from statrails.paths import statrails_home
from statrails.worker.datasets import DEFAULT_CONFIG, datasets_path, status_of, user_datasets_path

CROSSTAB_MAX = 20  # cross-tab a derived column when it and its inputs have at most this many values
PROBLEMS = (SpecError, SourceError, StepError, RoleError, ContractError, engine.PrepareError, KeyError)

ROLE_HINTS = {  # role -> column-name patterns (case-insensitive), first match wins
    "subject_id": r"usubjid|subjid|subj|subject|patient|^id$",
    "time": r"^aval$|^time$|^days?$|^months?$|^futime$|^etime$|^os_?time$|^pfs_?time$",
    "event": r"^cnsr$|^event$|^status$|^death$|^dead$|^died$",
    "visit": r"^avisit$|^visit$|^avisitn$|^week$",
}


def _out(*parts) -> None:
    print(*parts, flush=True)


def _err(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def _msg(e: Exception) -> str:
    return str(e.args[0]) if isinstance(e, KeyError) and e.args else str(e)


def _cache() -> Path:
    return statrails_home() / "cache"


# --------------------------------------------------------------------- init


def _default_id(path: Path) -> str:
    ds_id = re.sub(r"[^a-z0-9_]+", "_", path.stem.lower()).strip("_") or "dataset"
    return ds_id if ds_id[0].isalpha() else f"d_{ds_id}"


def _profile(path: Path) -> tuple[pl.DataFrame, dict, dict]:
    """(frame, labels, levels) as the engine would read the file."""
    fmt = FILE_FORMATS.get(path.suffix.lower())
    if fmt is None:
        raise SpecError(f"{path.name}: unsupported file type; use one of {', '.join(sorted(FILE_FORMATS))}")
    if fmt == "parquet":
        src = read_parquet_levels(path)
        return src.df, src.labels, src.levels
    df, labels = read_data_file(path, fmt)
    return df, labels, {}


def _role_suggestions(df: pl.DataFrame) -> dict[str, str]:
    out: dict[str, str] = {}
    for role, pattern in ROLE_HINTS.items():
        for name in df.columns:
            if re.search(pattern, name, re.IGNORECASE) and name not in out.values():
                out[role] = name
                break
    return out


def _yaml_scalar(value) -> str:
    """A YAML-safe scalar: JSON strings are valid YAML and never read as booleans."""
    return json.dumps(value, ensure_ascii=False)


def render_entry(ds_id: str, source: str, df: pl.DataFrame, labels: dict, levels: dict) -> str:
    inferred = infer_levels(df, set(levels))
    roles = _role_suggestions(df)
    lines = [
        "",
        f"  {ds_id}:  # draft from `statrails data init`; review, then `statrails data confirm {ds_id}`",
        f"    description: {_yaml_scalar(f'{Path(source).name} ({df.height} rows, {df.width} columns)')}",
        f"    source: {_yaml_scalar(source)}",
    ]
    if labels:
        lines.append(f"    # {len(labels)} column label(s) come from the file.")
    if inferred:
        lines += ["    # Text columns read as factors, levels sorted. To set the order, uncomment and reorder:",
                  "    # steps:", "    #   - levels:"]
        lines += [f"    #       {_yaml_scalar(n)}: [{', '.join(_yaml_scalar(v) for v in lv)}]"
                  for n, lv in inferred.items()]
    if levels:
        lines.append(f"    # Level order kept from the file for: {', '.join(levels)}.")
    if roles:
        hint = ", ".join(f"{r}: {c}" for r, c in roles.items())
        lines.append("    # Suggested roles (check each; an event must be 0/1, e.g. derive event: 1 - CNSR):")
        lines.append(f"    # column_roles: {{{hint}}}")
    else:
        lines.append("    # column_roles: {time: ..., event: ..., subject_id: ...}")
    return "\n".join(lines) + "\n"


def cmd_init(args) -> int:
    src = Path(args.file).resolve()
    if not src.is_file():
        _err(f"No such file: {args.file}")
        return 2
    path = Path(args.datasets or os.environ.get("STATRAILS_DATASETS") or user_datasets_path())
    if path.resolve() == DEFAULT_CONFIG.resolve():
        _err("Refusing to edit the shipped demo datasets file; pass --datasets FILE.")
        return 2
    ds_id = args.id or _default_id(src)
    original = path.read_bytes() if path.is_file() else None
    if original is not None:
        existing = (yaml.safe_load(original.decode("utf-8")) or {}).get("datasets") or {}
        if ds_id in existing:
            _err(f"Dataset '{ds_id}' already exists in {path}; choose another --id.")
            return 1
    try:
        df, labels, levels = _profile(src)
    except PROBLEMS as e:
        _err(f"Cannot read {src.name}: {e}")
        return 1
    try:
        source = src.relative_to(path.resolve().parent).as_posix()
    except ValueError:
        source = src.as_posix()
    entry = render_entry(ds_id, source, df, labels, levels)
    if original is None:
        path.parent.mkdir(parents=True, exist_ok=True)
        head = b"# StatRails datasets (see docs/data-registration.md).\ndatasets:\n"
    else:
        head = original if original.endswith(b"\n") or not original else original + b"\n"
    path.write_bytes(head + entry.encode("utf-8"))
    try:
        specs = load_specs(path)
        assert ds_id in specs
    except (PROBLEMS + (AssertionError, yaml.YAMLError)) as e:
        if original is None:
            path.unlink()
        else:
            path.write_bytes(original)
        _err(f"Could not append to {path} (left unchanged): {e}")
        return 1
    _out(f"Added draft dataset '{ds_id}' to {path}.")
    if path.resolve() == user_datasets_path().resolve() and original is None:
        _out("`statrails worker connect` now serves this file instead of the shipped demo datasets.")
    return _check(path, [ds_id])


# -------------------------------------------------------------------- check


def _fmt_table(df: pl.DataFrame) -> list[str]:
    cols = [[str(c)] + ["NA" if v is None else str(v) for v in df.get_column(c).to_list()] for c in df.columns]
    widths = [max(map(len, c)) for c in cols]
    return ["  ".join(c[i].ljust(w) for c, w in zip(cols, widths)).rstrip() for i in range(df.height + 1)]


def derive_report(col: str, expr: str, inputs: pl.DataFrame, result: pl.Series) -> list[str]:
    lines = [f"{col} = {expr}"]
    out = result.alias(col if col not in inputs.columns else f"{col} (new)")
    frame = inputs.with_columns(out)
    small = all(frame.get_column(c).n_unique() <= CROSSTAB_MAX for c in frame.columns)
    if inputs.width and small:
        tab = frame.group_by(frame.columns).len("n").sort(frame.columns, nulls_last=True)
        lines += _fmt_table(tab)
    else:
        if result.dtype.is_numeric() or result.dtype.is_temporal():
            lines.append(f"range {result.min()} to {result.max()}; {result.null_count()} missing")
        else:
            lines.append(f"{result.n_unique()} distinct values; {result.null_count()} missing")
        lines += _fmt_table(frame.head(5))
    return lines


def _needs_person(p: engine.PreparedDataset) -> list[str]:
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


def _prepare_each(path: Path, ids: list[str] | None, *, refresh: bool, on_derive=None):
    """Yield (id, PreparedDataset | None, problem) in `from:` order; a failed
    parent skips its views."""
    specs = load_specs(path)
    unknown = [i for i in ids or [] if i not in specs]
    if unknown:
        raise KeyError(f"no dataset named {', '.join(unknown)} in {path}")
    wanted = engine._with_ancestors(specs, set(ids)) if ids else set(specs)
    confirmations = confirm.load(confirm.confirmations_path(path))
    r_versions = r_package_versions({s.r_package for s in specs.values() if s.r_package and s.id in wanted})
    done: dict[str, engine.PreparedDataset | None] = {}
    for ds_id, spec in specs.items():
        if ds_id not in wanted:
            continue
        parent = done.get(spec.view_of) if spec.view_of else None
        if spec.view_of and parent is None:
            done[ds_id] = None
            yield ds_id, None, f"not prepared: its parent '{spec.view_of}' failed"
            continue
        rh = recipe_hash(spec, parent.recipe_hash if parent else None, r_versions)
        status, note = status_of(confirmations, ds_id, rh)
        try:
            p = engine.prepare(spec, _cache(), parent=parent, refresh=refresh, status=status, r_versions=r_versions,
                               status_note=note, on_derive=on_derive)
        except PROBLEMS as e:
            done[ds_id] = None
            yield ds_id, None, _msg(e)
            continue
        done[ds_id] = p
        yield ds_id, p, None


def _check(path: Path, ids: list[str] | None) -> int:
    derives: dict[str, list] = {}
    try:
        results = list(_prepare_each(path, ids, refresh=True,
                                     on_derive=lambda ds, *a: derives.setdefault(ds, []).append(a)))
    except PROBLEMS as e:
        _err(_msg(e))
        return 1
    failed = 0
    show = set(ids) if ids else None
    for ds_id, p, problem in results:
        if show is not None and ds_id not in show:
            continue
        if problem:
            failed += 1
            _out(f"\n== {ds_id}: PROBLEM\n  {problem}")
            continue
        meta = p.metadata
        kind = f"view of {p.spec.view_of}" if p.spec.view_of else meta.get("source")
        _out(f"\n== {ds_id} ({meta['status']}; {meta['n_rows']} rows, {len(meta['columns'])} columns; {kind})")
        for w in p.warnings:
            _out(f"  warning: {w}")
        roles = {c["role"]: c["name"] for c in meta["columns"] if c.get("role")}
        _out(f"  roles: {', '.join(f'{r}={c}' for r, c in roles.items()) or 'none'}")
        for col, expr, inputs, result in derives.get(ds_id, []):
            _out("  derived " + "\n    ".join(derive_report(col, expr, inputs, result)))
        for c in meta["columns"]:
            if c["type"] == "factor":
                lv = p.contract["columns"][[x["name"] for x in p.contract["columns"]].index(c["name"])].get("levels")
                _out(f"  factor {c['name']} ({c.get('levels_source')}): {', '.join(map(str, lv or []))}")
        if meta["status"] == "draft":
            _out("  needs a person:")
            for line in _needs_person(p):
                _out(f"    - {line}")
    return 1 if failed else 0


def cmd_check(args) -> int:
    return _check(datasets_path(args.datasets), args.ids or None)


# ---------------------------------------------------------- confirm / list


def _one(path: Path, ds_id: str) -> engine.PreparedDataset | None:
    try:
        for got_id, p, problem in _prepare_each(path, [ds_id], refresh=False):
            if got_id == ds_id:
                if problem:
                    _err(f"{ds_id}: {problem}")
                return p
    except PROBLEMS as e:
        _err(_msg(e))
    return None


def cmd_confirm(args) -> int:
    path = datasets_path(args.datasets)
    p = _one(path, args.id)
    if p is None:
        return 1
    entry = confirm.confirm(confirm.confirmations_path(path), args.id, p.recipe_hash, args.by or getpass.getuser())
    _out(f"Confirmed '{args.id}' (recipe {p.recipe_hash[:21]}...) by {entry['by']} in "
         f"{confirm.confirmations_path(path)}. Any later change to its entry or source makes it draft again.")
    return 0


def cmd_list(args) -> int:
    path = datasets_path(args.datasets)
    try:
        specs = load_specs(path)
        results = list(_prepare_each(path, None, refresh=False))
    except PROBLEMS as e:
        _err(_msg(e))
        return 1
    rows = []
    for ds_id, p, problem in results:
        spec = specs[ds_id]
        source = f"view of {spec.view_of}" if spec.view_of else spec.source_kind
        if p is None:
            rows.append({"id": ds_id, "status": "error", "rows": "", "columns": "", "source": source, "served": ""})
            continue
        rows.append({"id": ds_id, "status": p.metadata["status"], "rows": p.metadata["n_rows"],
                     "columns": len(p.metadata["columns"]), "source": source, "served": "yes" if spec.serve else "no"})
    _out(f"{path}")
    if rows:
        for line in _fmt_table(pl.DataFrame([{k: str(v) for k, v in r.items()} for r in rows])):
            _out("  " + line)
    return 1 if any(r["status"] == "error" for r in rows) else 0


# ------------------------------------------------------------------- export


def cmd_export(args) -> int:
    path = datasets_path(args.datasets)
    p = _one(path, args.id)
    if p is None:
        return 1
    dest = Path(args.dir)
    dest.mkdir(parents=True, exist_ok=True)
    for name in ("data.parquet", "contract.json"):
        shutil.copy(p.out_dir / name, dest / name)
    _out(f"Wrote data.parquet and contract.json for '{args.id}' ({p.contract['hash']}) to {dest}. "
         "Put an exported script.R beside them and run it.")
    return 0


# ------------------------------------------------------------------- parser


def add_parser(sub) -> None:
    d = sub.add_parser("data", help="Register and check datasets (init, check, confirm, list, export).")
    dsub = d.add_subparsers(dest="data_command", required=True)

    def common(p):
        p.add_argument("--datasets", default=None, help="Datasets file (default: $STATRAILS_DATASETS, then "
                       "~/.statrails/datasets.yaml if it exists, then the shipped demo file).")
        return p

    i = common(dsub.add_parser("init", help="Append a draft entry for a data file."))
    i.add_argument("file")
    i.add_argument("--id", default=None, help="Dataset id (default: from the file name).")
    i.set_defaults(func=cmd_init)
    c = common(dsub.add_parser("check", help="Prepare afresh and show what to review."))
    c.add_argument("ids", nargs="*")
    c.set_defaults(func=cmd_check)
    f = common(dsub.add_parser("confirm", help="Record that a person checked the registration."))
    f.add_argument("id")
    f.add_argument("--by", default=None, help="Who confirmed (default: your user name).")
    f.set_defaults(func=cmd_confirm)
    common(dsub.add_parser("list", help="List datasets with status, rows and columns.")).set_defaults(func=cmd_list)
    e = common(dsub.add_parser("export", help="Copy data.parquet + contract.json, for an exported script.R."))
    e.add_argument("id")
    e.add_argument("dir")
    e.set_defaults(func=cmd_export)
