"""The preparation engine: source -> steps -> levels -> normalize -> role
checks -> write (data.parquet, contract.json, metadata.json) -> conformance
check. The cache key is the recipe hash.

    specs = load_specs(path)
    prepared = prepare_all(specs, cache_dir)
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass, field
from pathlib import Path

import polars as pl

from statrails.data import contract as C
from statrails.data import sources
from statrails.data.infer import infer_levels
from statrails.data.metadata import build_metadata, source_description
from statrails.data.prepgen import render_prep
from statrails.data.profile import derive_check
from statrails.data.roles import check_role_contracts
from statrails.data.spec import ENGINE_VERSION, DatasetSpec, recipe_hash, r_package_versions, sha256_file
from statrails.data.steps import StepState, apply_na_values, apply_steps


class PrepareError(RuntimeError):
    pass


@dataclass
class PreparedDataset:
    id: str
    out_dir: Path
    metadata: dict
    contract: dict
    recipe_hash: str
    spec: DatasetSpec
    warnings: list[str] = field(default_factory=list)
    stages: list[dict] = field(default_factory=list)  # the `from:` chain, root first (prepgen.py)

    @property
    def data_path(self) -> Path:
        return self.out_dir / "data.parquet"

    @property
    def contract_path(self) -> Path:
        return self.out_dir / "contract.json"

    def job_dataset(self) -> dict:
        """The dataset part of a tool request (run_tool.R reads the data
        through contract.json; render_script writes the hash check).
        `column_roles` lets R refuse a run that leaves a marked visit column
        unbound (repeated_measures, TK4)."""
        return {"id": self.id, "hash": self.metadata.get("hash"), "source": self.metadata.get("source"),
                "status": self.metadata.get("status"), "recipe_hash": self.recipe_hash,
                "column_roles": dict(self.spec.column_roles or {})}

    @property
    def prep_script(self) -> str | None:
        """The standalone prep.py (export part 1)."""
        path = self.out_dir / "prep.py"
        return path.read_text(encoding="utf-8") if path.is_file() else None


def _write_json(path: Path, obj) -> None:
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")


def _read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _set_status(metadata: dict, status: str, status_note: str | None) -> bool:
    """Put status (and its note) into metadata; True if anything changed."""
    before = (metadata.get("status"), metadata.get("status_note"))
    metadata["status"] = status
    if status_note:
        metadata["status_note"] = status_note
    else:
        metadata.pop("status_note", None)
    return before != (metadata.get("status"), metadata.get("status_note"))


def _from_cache(spec: DatasetSpec, out_dir: Path, rh: str, status: str,
                status_note: str | None = None) -> PreparedDataset | None:
    files = [out_dir / n for n in ("recipe.json", "data.parquet", "contract.json", "metadata.json", "prep.py")]
    if not all(f.is_file() for f in files):
        return None
    recipe = _read_json(files[0])
    if recipe.get("recipe_hash") != rh or "derive_checks" not in recipe:  # a cache from before profiling
        return None
    metadata = _read_json(files[3])
    if _set_status(metadata, status, status_note):  # confirmation changed, data did not
        _write_json(files[3], metadata)
    return PreparedDataset(spec.id, out_dir, metadata, _read_json(files[2]), rh, spec,
                           list(recipe.get("warnings") or []), list(recipe.get("stages") or []))


def _view_input(parent: PreparedDataset) -> tuple[pl.DataFrame, dict, dict, dict]:
    """A view starts from its parent's prepared data: levels, their sources
    and labels come along."""
    df = pl.read_parquet(parent.data_path)
    levels = {c["name"]: c["levels"] for c in parent.contract["columns"] if c["type"] == "factor"}
    meta_cols = {c["name"]: c for c in parent.metadata["columns"]}
    levels_source = {n: meta_cols[n].get("levels_source") or "source" for n in levels}
    labels = {n: c["label"] for n, c in meta_cols.items() if c.get("label")}
    return df, levels, levels_source, labels


def build(spec: DatasetSpec, out_dir: Path, rh: str, *, parent: PreparedDataset | None = None,
          status: str = "draft", status_note: str | None = None, on_derive=None) -> PreparedDataset:
    """Prepare from scratch. on_derive(ds_id, col, expr, inputs, result) is
    called for each derived column (statrails data check)."""
    warnings: list[str] = []
    if spec.view_of is not None:
        if parent is None:
            raise PrepareError(f"dataset '{spec.id}': its parent '{spec.view_of}' was not prepared")
        df, src_levels, src_levels_source, labels = _view_input(parent)
        source, source_sha = parent.metadata.get("source"), parent.metadata.get("source_sha256")
    else:
        src = sources.load(spec)
        df, labels, warnings = src.df, dict(src.labels), list(src.warnings)
        src_levels = src.levels
        src_levels_source = {n: "source" for n in src_levels}
        source = source_description(spec)
        source_sha = sha256_file(spec.source_path) if spec.source_path is not None else None

    df = apply_na_values(df, spec.na_values, spec.id)
    derive_checks: list[dict] = []

    def hook(col, expr, inputs, result):
        derive_checks.append(derive_check(col, expr, inputs, result, spec.column_roles.get("subject_id")))
        if on_derive:
            on_derive(spec.id, col, expr, inputs, result)

    df, state = apply_steps(spec.id, df, spec.steps, StepState(on_derive=hook))

    # Levels: declared (a levels step) > carried by the source > inferred.
    levels: dict[str, list] = {}
    levels_source: dict[str, str] = {}
    for name, lv in src_levels.items():
        if name in df.columns and name not in state.touched:
            levels[name], levels_source[name] = lv, src_levels_source[name]
    for name, lv in state.declared_levels.items():
        levels[name], levels_source[name] = lv, "declared"
    # A column marked subject_id is an identifier: never a factor by inference.
    not_inferred = set(levels) | {spec.column_roles["subject_id"]} if "subject_id" in spec.column_roles else set(levels)
    for name, lv in infer_levels(df, not_inferred).items():
        levels[name], levels_source[name] = lv, "inferred"

    try:
        df, cols = C.normalize(df, levels)
    except C.ContractError as e:
        raise PrepareError(f"dataset '{spec.id}': {e}") from e
    df, cols = check_role_contracts(spec.id, df, cols, spec.column_roles)

    unknown = [n for n in spec.labels if n not in df.columns]
    if unknown:
        raise PrepareError(f"dataset '{spec.id}': labels: no column named {', '.join(unknown)}")
    labels = {n: v for n, v in {**labels, **spec.labels}.items() if n in df.columns}

    if out_dir.exists():
        shutil.rmtree(out_dir)
    contract = C.write_prepared(df, cols, out_dir)
    problems = C.check(out_dir / "data.parquet", contract)
    if problems:
        raise PrepareError(f"dataset '{spec.id}': prepared data fails the contract: {'; '.join(problems)}")
    metadata = build_metadata(
        spec, df, contract, roles=spec.column_roles, labels=labels, levels_source=levels_source,
        recipe_hash=rh, status=status, source=source, source_sha256=source_sha,
        prepared_with={"engine": ENGINE_VERSION, "polars": pl.__version__})
    _set_status(metadata, status, status_note)
    _write_json(out_dir / "metadata.json", metadata)
    stage = {"id": spec.id, "na_values": spec.na_values, "steps": spec.steps, "columns": contract["columns"]}
    if parent is not None:
        stages = parent.stages + [stage]
    else:
        stage["source"] = {
            "kind": spec.source_kind, "format": spec.file_format,
            "basename": Path(spec.source).name if spec.source_path is not None else None,
            "sha256": source_sha,
            "r_source": spec.source if spec.source_kind in ("r_pkg", "r_expr") else None,
            "r_derive": spec.r_derive or None,
        }
        stages = [stage]
    (out_dir / "prep.py").write_text(render_prep(spec.id, stages, contract["hash"]), encoding="utf-8", newline="\n")
    _write_json(out_dir / "recipe.json", {"recipe_hash": rh, "warnings": warnings, "derived": state.derived,
                                          "derive_checks": derive_checks, "stages": stages})
    return PreparedDataset(spec.id, out_dir, metadata, contract, rh, spec, warnings, stages)


def prepare(spec: DatasetSpec, cache_dir: Path, *, parent: PreparedDataset | None = None, refresh: bool = False,
            status: str = "draft", r_versions: dict[str, str] | None = None,
            status_note: str | None = None, on_derive=None) -> PreparedDataset:
    """Prepare one dataset (a view needs its prepared parent), reusing the
    cache when the recipe hash is unchanged."""
    rh = recipe_hash(spec, parent.recipe_hash if parent else None, r_versions)
    out_dir = Path(cache_dir) / spec.id
    if not refresh:
        hit = _from_cache(spec, out_dir, rh, status, status_note)
        if hit is not None:
            return hit
    return build(spec, out_dir, rh, parent=parent, status=status, status_note=status_note, on_derive=on_derive)


def prepare_all(specs: dict[str, DatasetSpec], cache_dir: Path, *, refresh: bool = False,
                status_of=None, only: set[str] | None = None) -> dict[str, PreparedDataset]:
    """Prepare datasets in `from:` order (load_specs gives that order).
    `status_of(spec, recipe_hash)` decides draft/confirmed (default draft):
    a status, or (status, note). `only` limits the run to these ids and
    their ancestors."""
    wanted = set(specs) if only is None else _with_ancestors(specs, only)
    r_versions = r_package_versions({s.r_package for s in specs.values() if s.r_package and s.id in wanted})
    out: dict[str, PreparedDataset] = {}
    for ds_id, spec in specs.items():
        if ds_id not in wanted:
            continue
        parent = out.get(spec.view_of) if spec.view_of else None
        rh = recipe_hash(spec, parent.recipe_hash if parent else None, r_versions)
        status, note = (status_of(spec, rh) if status_of else "draft"), None
        if isinstance(status, tuple):
            status, note = status
        out[ds_id] = prepare(spec, cache_dir, parent=parent, refresh=refresh, status=status, r_versions=r_versions,
                             status_note=note)
    return out


def _with_ancestors(specs: dict[str, DatasetSpec], ids: set[str]) -> set[str]:
    out: set[str] = set()
    for ds_id in ids:
        if ds_id not in specs:
            raise KeyError(f"no dataset '{ds_id}'")
        while ds_id is not None and ds_id not in out:
            out.add(ds_id)
            ds_id = specs[ds_id].view_of
    return out
