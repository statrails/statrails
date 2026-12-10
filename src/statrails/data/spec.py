"""Parse a datasets file into typed dataset specs, and compute recipe hashes.

A dataset entry has exactly one of
  source: a file (data/x.csv .parquet .xlsx .xls .sas7bdat .xpt .sav .dta),
          a source script (prep.R / prep.py), pkg::name, or an inline R expression
  from:   another dataset id (a view)
plus optional description, na_values, steps, labels, column_roles, serve, and
(only with an R source) a legacy `derive` map of R expressions.

Steps (applied in order, each a one-key mapping): filter (SQL), derive
({column: SQL}), pivot_longer, levels ({column: [levels]}), select, drop,
na_values. See docs/data-registration.md.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

import yaml

ENGINE_VERSION = "1"

ENTRY_KEYS = {"description", "source", "from", "derive", "steps", "na_values", "labels", "column_roles", "serve"}
STEP_KINDS = {"filter", "derive", "pivot_longer", "levels", "select", "drop", "na_values"}
PIVOT_KEYS = {"columns", "names_to", "values_to", "names_pattern"}

FILE_FORMATS = {".csv": "csv", ".parquet": "parquet", ".xlsx": "excel", ".xls": "excel",
                ".sas7bdat": "sas7bdat", ".xpt": "xpt", ".sav": "sav", ".dta": "dta"}
SCRIPT_KINDS = {".r": "prep_r", ".py": "prep_py"}
R_PKG_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9.]*::[A-Za-z.][A-Za-z0-9._]*$")
PATH_LIKE = re.compile(r"^[^\s()\[\]{}'\"`;,]+$")


class SpecError(ValueError):
    """A datasets file that cannot be used; the message names the dataset."""


@dataclass
class DatasetSpec:
    id: str
    entry: dict  # the raw YAML entry
    base_dir: Path  # paths in the entry are relative to the datasets file
    description: str = ""
    source: str | None = None
    source_kind: str | None = None  # file | prep_r | prep_py | r_pkg | r_expr
    file_format: str | None = None  # for source_kind file
    view_of: str | None = None
    r_derive: dict = field(default_factory=dict)
    na_values: list | dict | None = None
    steps: list[dict] = field(default_factory=list)
    labels: dict = field(default_factory=dict)
    column_roles: dict = field(default_factory=dict)
    serve: bool = True

    @property
    def is_r_source(self) -> bool:
        return self.source_kind in ("r_pkg", "r_expr", "prep_r")

    @property
    def source_path(self) -> Path | None:
        if self.source_kind in ("file", "prep_r", "prep_py"):
            return (self.base_dir / self.source).resolve()
        return None

    @property
    def r_package(self) -> str | None:
        return self.source.split("::", 1)[0] if self.source_kind == "r_pkg" else None


def classify_source(source: str) -> tuple[str, str | None]:
    """(source_kind, file_format) of a `source:` string."""
    s = source.strip()
    if R_PKG_PATTERN.match(s):
        return "r_pkg", None
    if PATH_LIKE.match(s):
        suffix = Path(s).suffix.lower()
        if suffix in FILE_FORMATS:
            return "file", FILE_FORMATS[suffix]
        if suffix in SCRIPT_KINDS:
            return SCRIPT_KINDS[suffix], None
    return "r_expr", None


def _fail(ds_id: str, msg: str) -> SpecError:
    return SpecError(f"dataset '{ds_id}': {msg}")


def _check_steps(ds_id: str, steps) -> list[dict]:
    if steps is None:
        return []
    if not isinstance(steps, list):
        raise _fail(ds_id, "steps must be a list")
    out = []
    for i, step in enumerate(steps, 1):
        if not isinstance(step, dict) or len(step) != 1:
            raise _fail(ds_id, f"step {i} must be a mapping with exactly one of {sorted(STEP_KINDS)}")
        (kind, arg), = step.items()
        where = f"step {i} ({kind})"
        if kind not in STEP_KINDS:
            raise _fail(ds_id, f"step {i}: unknown step '{kind}' (allowed: {', '.join(sorted(STEP_KINDS))})")
        if kind == "filter" and not (isinstance(arg, str) and arg.strip()):
            raise _fail(ds_id, f"{where}: must be a SQL expression")
        if kind == "derive" and not (isinstance(arg, dict) and arg
                                     and all(isinstance(v, str) and v.strip() for v in arg.values())):
            raise _fail(ds_id, f"{where}: must map column names to SQL expressions")
        if kind == "levels" and not (isinstance(arg, dict) and arg and all(isinstance(v, list) for v in arg.values())):
            raise _fail(ds_id, f"{where}: must map column names to level lists")
        if kind == "levels":
            for col, lv in arg.items():
                if any(isinstance(v, bool) for v in lv):
                    raise _fail(ds_id, f"{where}: levels of '{col}' contain true/false; YAML reads unquoted "
                                       "yes/no/on/off/true/false as booleans, so quote them (e.g. ['no', 'yes'])")
        if kind in ("select", "drop") and not (isinstance(arg, list) and arg and all(isinstance(v, str) for v in arg)):
            raise _fail(ds_id, f"{where}: must be a list of column names")
        if kind == "na_values":
            _check_na_values(ds_id, arg, where)
        if kind == "pivot_longer":
            if not isinstance(arg, dict):
                raise _fail(ds_id, f"{where}: must be a mapping")
            unknown = set(arg) - PIVOT_KEYS
            if unknown:
                raise _fail(ds_id, f"{where}: unknown key(s) {sorted(unknown)} (allowed: {sorted(PIVOT_KEYS)})")
            for key in ("columns", "names_to", "values_to"):
                if key not in arg:
                    raise _fail(ds_id, f"{where}: '{key}' is required")
            if not (isinstance(arg["columns"], str) or isinstance(arg["columns"], list)):
                raise _fail(ds_id, f"{where}: columns must be a glob pattern or a list of column names")
        out.append({kind: arg})
    return out


def _check_na_values(ds_id: str, arg, where: str) -> None:
    scalar = (str, int, float)
    ok = (isinstance(arg, list) and all(isinstance(v, scalar) for v in arg)) or (
        isinstance(arg, dict) and all(isinstance(v, list) and all(isinstance(x, scalar) for x in v) for v in arg.values()))
    if not ok:
        raise _fail(ds_id, f"{where}: must be a list of values, or a mapping of column -> list of values")


def parse_entry(ds_id: str, entry: dict, base_dir: Path) -> DatasetSpec:
    if not isinstance(entry, dict):
        raise _fail(ds_id, "entry must be a mapping")
    unknown = set(entry) - ENTRY_KEYS
    if unknown:
        raise _fail(ds_id, f"unknown key(s) {sorted(unknown)} (allowed: {', '.join(sorted(ENTRY_KEYS))})")
    has_source, has_from = "source" in entry, "from" in entry
    if has_source == has_from:
        raise _fail(ds_id, "needs exactly one of 'source' or 'from'")
    spec = DatasetSpec(id=ds_id, entry=entry, base_dir=Path(base_dir),
                       description=str(entry.get("description") or "").strip())
    if has_source:
        source = entry["source"]
        if not isinstance(source, str) or not source.strip():
            raise _fail(ds_id, "source must be a file, a source script, pkg::name or an R expression")
        spec.source = source
        spec.source_kind, spec.file_format = classify_source(source)
    else:
        if not isinstance(entry["from"], str) or not entry["from"]:
            raise _fail(ds_id, "from must be a dataset id")
        spec.view_of = entry["from"]
    derive = entry.get("derive")
    if derive is not None:
        if not spec.is_r_source or spec.source_kind == "prep_r":
            raise _fail(ds_id, "a top-level 'derive' map holds R expressions and needs an R source "
                               "(pkg::name or an inline R expression); use a `derive` step with SQL instead")
        if not isinstance(derive, dict) or not all(isinstance(v, str) for v in derive.values()):
            raise _fail(ds_id, "derive must map column names to R expressions")
        spec.r_derive = dict(derive)
    if "na_values" in entry:
        _check_na_values(ds_id, entry["na_values"], "na_values")
        spec.na_values = entry["na_values"]
    spec.steps = _check_steps(ds_id, entry.get("steps"))
    for key in ("labels", "column_roles"):
        val = entry.get(key) or {}
        if not isinstance(val, dict) or not all(isinstance(v, str) for v in val.values()):
            raise _fail(ds_id, f"{key} must map names to strings")
        setattr(spec, key, dict(val))
    serve = entry.get("serve", True)
    if not isinstance(serve, bool):
        raise _fail(ds_id, "serve must be true or false")
    spec.serve = serve
    return spec


def load_specs(path: Path) -> dict[str, DatasetSpec]:
    """Parse a datasets file. Views come after their parents (topological
    order); a `from:` cycle or an unknown parent is an error."""
    path = Path(path)
    config = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    datasets = config.get("datasets") or {}
    if not isinstance(datasets, dict):
        raise SpecError(f"{path}: 'datasets' must be a mapping")
    specs = {str(k): parse_entry(str(k), v, path.parent) for k, v in datasets.items()}
    return {ds_id: specs[ds_id] for ds_id in _view_order(specs)}


def _view_order(specs: dict[str, DatasetSpec]) -> list[str]:
    order: list[str] = []
    state: dict[str, str] = {}

    def visit(ds_id: str, chain: list[str]) -> None:
        if state.get(ds_id) == "done":
            return
        if state.get(ds_id) == "active":
            cycle = chain[chain.index(ds_id):] + [ds_id]
            raise SpecError(f"datasets form a 'from:' cycle: {' -> '.join(cycle)}")
        state[ds_id] = "active"
        parent = specs[ds_id].view_of
        if parent is not None:
            if parent not in specs:
                raise SpecError(f"dataset '{ds_id}': from '{parent}', which is not defined")
            visit(parent, chain + [ds_id])
        state[ds_id] = "done"
        order.append(ds_id)

    for ds_id in specs:
        visit(ds_id, [])
    return order


# ------------------------------------------------------------------ recipe hash


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


_R_PKG_VERSIONS: dict[str, str] = {}


def r_package_versions(packages: set[str]) -> dict[str, str]:
    """Installed versions of R packages (one Rscript call for the missing
    ones; memoized for the process). A package that is not installed maps to
    "not installed"."""
    missing = sorted(p for p in packages if p not in _R_PKG_VERSIONS)
    if missing:
        from statrails.worker.runtimes import r_runtime

        expr = ("for (p in commandArgs(TRUE)) cat(p, tryCatch(as.character(utils::packageVersion(p)), "
                "error = function(e) 'not installed'), '\\n')")
        with tempfile.TemporaryDirectory(prefix="statrails-rver-", ignore_cleanup_errors=True) as home:
            spec = r_runtime().launch_spec_expr(expr, missing, home=Path(home))
            proc = subprocess.run(spec.argv, env=spec.env, cwd=spec.cwd, capture_output=True, text=True,
                                  encoding="utf-8", timeout=120)
        if proc.returncode != 0:
            raise RuntimeError(f"R failed listing package versions:\n{proc.stderr[-2000:]}")
        for line in proc.stdout.splitlines():
            parts = line.split()
            if len(parts) >= 2:
                _R_PKG_VERSIONS[parts[0]] = " ".join(parts[1:])
    return {p: _R_PKG_VERSIONS.get(p, "not installed") for p in packages}


def recipe_hash(spec: DatasetSpec, parent_recipe_hash: str | None = None,
                r_versions: dict[str, str] | None = None) -> str:
    """sha256 of everything that decides the prepared data and its metadata:
    the entry (canonical JSON), the source file's bytes, the parent's recipe
    hash for a view, the engine and contract versions, and for pkg::name
    sources the installed R package's version."""
    from statrails.data.contract import CONTRACT_VERSION

    parts = {
        "entry": spec.entry,
        "engine_version": ENGINE_VERSION,
        "contract_version": CONTRACT_VERSION,
    }
    if spec.source_path is not None:
        if not spec.source_path.is_file():
            raise _fail(spec.id, f"source file not found: {spec.source}")
        parts["source_sha256"] = sha256_file(spec.source_path)
    if spec.view_of is not None:
        if parent_recipe_hash is None:
            raise ValueError(f"recipe_hash of view '{spec.id}' needs its parent's recipe hash")
        parts["parent_recipe_hash"] = parent_recipe_hash
    if spec.r_package is not None:
        versions = r_versions if r_versions is not None else r_package_versions({spec.r_package})
        parts["r_package"] = {spec.r_package: versions.get(spec.r_package, "not installed")}
    text = json.dumps(parts, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()
