"""The worker's datasets: load a datasets file and prepare each dataset with
the polars engine (statrails.data.engine). See docs/data-registration.md for
the file format and docs/data-contract.md for what preparation produces."""

from __future__ import annotations

import os
from pathlib import Path

from statrails.data import confirm
from statrails.data.engine import PreparedDataset, prepare, prepare_all as engine_prepare_all
from statrails.data.spec import load_specs, parse_entry
from statrails.paths import statrails_home

__all__ = ["DEFAULT_CONFIG", "PreparedDataset", "datasets_path", "load_config", "prepare_dataset", "prepare_all"]

DEFAULT_CONFIG = Path(__file__).with_name("datasets.yaml")


def user_datasets_path() -> Path:
    return statrails_home() / "datasets.yaml"


def datasets_path(cli_value: str | os.PathLike | None = None) -> Path:
    """The datasets file: --datasets, then $STATRAILS_DATASETS, then
    ~/.statrails/datasets.yaml if it exists, then the shipped demo file."""
    value = cli_value or os.environ.get("STATRAILS_DATASETS")
    if value:
        return Path(value)
    user = user_datasets_path()
    return user if user.is_file() else DEFAULT_CONFIG


def status_of(confirmations: dict, ds_id: str, rh: str) -> tuple[str, str | None]:
    """(status, note): draft with a note when the stored confirmation is for another recipe."""
    note = "changed since confirmed" if confirm.changed_since_confirmed(confirmations, ds_id, rh) else None
    return confirm.status(confirmations, ds_id, rh), note


def _cache(cache_dir: Path | None) -> Path:
    return Path(cache_dir or statrails_home() / "cache")


def load_config(path: Path | None = None) -> dict[str, dict]:
    """Every dataset entry in a datasets file (validated), by id."""
    return {ds_id: spec.entry for ds_id, spec in load_specs(Path(path or DEFAULT_CONFIG)).items()}


def prepare_dataset(ds_id: str, entry: dict, cache_dir: Path | None = None, refresh: bool = False) -> PreparedDataset:
    """Prepare one dataset entry that is not a view (file paths in it are
    relative to the shipped datasets file's directory). Its status comes from
    the shipped confirmations."""
    spec = parse_entry(ds_id, entry, DEFAULT_CONFIG.parent)
    if spec.view_of is not None:
        raise ValueError(f"dataset '{ds_id}' is a view; prepare it with prepare_all() so its parent comes first")
    from statrails.data.spec import recipe_hash

    confirmations = confirm.load(confirm.confirmations_path(DEFAULT_CONFIG))
    status = confirm.status(confirmations, ds_id, recipe_hash(spec))
    return prepare(spec, _cache(cache_dir), refresh=refresh, status=status)


def prepare_all(config_path: Path | None = None, cache_dir: Path | None = None, refresh: bool = False,
                include_unserved: bool = False) -> dict[str, PreparedDataset]:
    """Prepare every dataset in a datasets file (parents before views).
    Returns the served ones (`serve: false` datasets are prepared, for their
    views, but left out unless include_unserved)."""
    path = Path(config_path or DEFAULT_CONFIG)
    specs = load_specs(path)
    confirmations = confirm.load(confirm.confirmations_path(path))
    prepared = engine_prepare_all(specs, _cache(cache_dir), refresh=refresh,
                                  status_of=lambda spec, rh: status_of(confirmations, spec.id, rh))
    return {k: v for k, v in prepared.items() if include_unserved or specs[k].serve}
