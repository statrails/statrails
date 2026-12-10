"""The generated standalone prep.py (export part 1) on file sources.
Plan verification #34, #35; R sources are covered by test_export_scripts.py."""

from __future__ import annotations

import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import polars as pl
import pyreadstat

from statrails.data.engine import prepare_all
from statrails.data.spec import load_specs
from statrails.paths import REPO_ROOT

YAML = r"""
datasets:
  adtte:
    source: data/adtte.xpt
    na_values: ["."]
    serve: false
  os:
    from: adtte
    steps:
      - filter: "PARAMCD = 'OS'"
      - derive: {event: "1 - CNSR", time_months: "AVAL / 30.4375"}
      - levels: {TRT01P: [Placebo, "Drug 10mg", "Drug 20mg"]}
      - select: [USUBJID, TRT01P, time_months, event]
    column_roles: {subject_id: USUBJID, time: time_months, event: event}
  long:
    source: data/wide.csv
    na_values: ["."]
    steps:
      - pivot_longer: {columns: "FEV1_*", names_to: visit, values_to: FEV1, names_pattern: 'FEV1_(V\d+)'}
      - levels: {visit: [V1, V2]}
    column_roles: {subject_id: SUBJ, visit: visit}
"""


def setup(tmp: Path) -> dict:
    (tmp / "data").mkdir()
    pyreadstat.write_xport(pl.DataFrame({
        "USUBJID": [f"S{i:03d}" for i in range(6)] * 2,
        "PARAMCD": ["OS"] * 6 + ["PFS"] * 6,
        "AVAL": [10.0, 20, 30, 40, 50, 60] * 2,
        "CNSR": [0.0, 1, 0, 1, 0, 0] * 2,
        "TRT01P": ["Drug 10mg", "Placebo", "Drug 20mg"] * 4,
    }), str(tmp / "data" / "adtte.xpt"))
    (tmp / "data" / "wide.csv").write_text("SUBJ,FEV1_V1,FEV1_V2\na,1.5,.\nb,2.25,3\n", encoding="utf-8")
    (tmp / "datasets.yaml").write_text(textwrap.dedent(YAML), encoding="utf-8")
    return prepare_all(load_specs(tmp / "datasets.yaml"), tmp / "cache")


def run_prep(prep: Path, *args) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(prep), *map(str, args)], cwd=prep.parent, capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=300)


def test_prep_py_rebuilds_views_exactly(tmp_path):
    out = setup(tmp_path)
    for ds_id, source in (("os", "adtte.xpt"), ("long", "wide.csv")):
        d = tmp_path / f"export_{ds_id}"
        d.mkdir()
        (d / "prep.py").write_text(out[ds_id].prep_script, encoding="utf-8")
        shutil.copy(tmp_path / "data" / source, d / source)  # the default: the source beside prep.py
        proc = run_prep(d / "prep.py")
        assert proc.returncode == 0, proc.stderr
        assert proc.stdout.strip() == out[ds_id].contract["hash"]
        assert (d / "data.parquet").read_bytes() and (d / "contract.json").exists()
        # The source can also be given as an argument, from anywhere.
        (d / "elsewhere").mkdir()
        proc = run_prep(d / "prep.py", tmp_path / "data" / source, "--out", d / "elsewhere")
        assert proc.returncode == 0 and proc.stdout.strip() == out[ds_id].contract["hash"], proc.stderr


def test_prep_script_has_no_absolute_path(tmp_path):
    """#34."""
    out = setup(tmp_path)
    for p in out.values():
        text = p.prep_script
        for path in (tmp_path, REPO_ROOT, Path.home()):
            for form in (str(path), path.as_posix(), str(path).replace("\\", "\\\\")):
                assert form not in text, (p.id, form)
        assert "import statrails" not in text and "from statrails" not in text


def test_changed_source_is_refused_without_writing(tmp_path):
    """#35."""
    out = setup(tmp_path)
    d = tmp_path / "export"
    d.mkdir()
    (d / "prep.py").write_text(out["os"].prep_script, encoding="utf-8")
    df, _ = pyreadstat.read_xport(str(tmp_path / "data" / "adtte.xpt"), output_format="polars")
    pyreadstat.write_xport(df.with_columns(pl.col("AVAL") + 1), str(d / "adtte.xpt"))
    proc = run_prep(d / "prep.py")
    assert proc.returncode != 0 and "differs from the run's" in proc.stderr
    assert not (d / "data.parquet").exists() and not (d / "contract.json").exists()
