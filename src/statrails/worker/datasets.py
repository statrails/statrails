"""Load datasets.yaml and prepare each dataset (parquet + metadata) via R."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from statrails.paths import statrails_home
from statrails.worker.runtimes import r_runtime

DEFAULT_CONFIG = Path(__file__).with_name("datasets.yaml")


@dataclass
class PreparedDataset:
    id: str
    data_path: Path
    metadata: dict
    # How the data was built (source, derive, labels); exported scripts repeat it.
    spec: dict = field(default_factory=dict)

    def job_dataset(self) -> dict:
        """The dataset part of an R request. `column_roles` lets R refuse a run
        that leaves a marked visit column unbound (repeated_measures)."""
        return {"id": self.id, "hash": self.metadata.get("hash"), "source": self.spec.get("source"),
                "derive": self.spec.get("derive") or {}, "labels": self.spec.get("labels") or {},
                "column_roles": self.spec.get("column_roles") or {}}


def load_config(path: Path | None = None) -> dict[str, dict]:
    path = Path(path or DEFAULT_CONFIG)
    config = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    datasets = config.get("datasets") or {}
    for ds_id, spec in datasets.items():
        if "source" not in spec:
            raise ValueError(f"{path}: dataset '{ds_id}' has no source")
    return datasets


def _spec(ds_id: str, entry: dict, out_dir: Path) -> dict:
    return {
        "id": ds_id,
        "description": (entry.get("description") or "").strip(),
        "source": entry["source"],
        "derive": entry.get("derive") or {},
        "labels": entry.get("labels") or {},
        "column_roles": entry.get("column_roles") or {},
        "out_dir": str(out_dir),
    }


def prepare_dataset(ds_id: str, entry: dict, cache_dir: Path | None = None, refresh: bool = False) -> PreparedDataset:
    """Prepare one dataset, reusing the cache when the spec is unchanged."""
    out_dir = Path(cache_dir or statrails_home() / "cache") / ds_id
    spec = _spec(ds_id, entry, out_dir)
    spec_file, meta_file, data_file = out_dir / "spec.json", out_dir / "metadata.json", out_dir / "data.parquet"
    if (
        not refresh
        and spec_file.exists()
        and meta_file.exists()
        and data_file.exists()
        and json.loads(spec_file.read_text(encoding="utf-8")) == spec
    ):
        return PreparedDataset(ds_id, data_file, json.loads(meta_file.read_text(encoding="utf-8")), spec)

    proc = r_runtime().prepare(spec)
    if proc.returncode != 0:
        raise RuntimeError(f"Preparing dataset '{ds_id}' failed:\n{proc.stdout}\n{proc.stderr}")
    metadata = json.loads(meta_file.read_text(encoding="utf-8"))
    spec_file.write_text(json.dumps(spec, indent=2), encoding="utf-8")
    return PreparedDataset(ds_id, data_file, metadata, spec)


def prepare_all(config_path: Path | None = None, cache_dir: Path | None = None, refresh: bool = False) -> dict[str, PreparedDataset]:
    return {
        ds_id: prepare_dataset(ds_id, entry, cache_dir, refresh)
        for ds_id, entry in load_config(config_path).items()
    }
