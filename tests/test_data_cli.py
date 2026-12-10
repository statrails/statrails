"""`statrails data` CLI (data registration plan M4: #21-#23)."""

from __future__ import annotations

from pathlib import Path

import polars as pl
import pyreadstat
import pytest

from statrails.cli import main
from statrails.data import confirm
from statrails.data.contract import read_contract_json
from statrails.worker.datasets import DEFAULT_CONFIG, datasets_path

HEADER = "# my datasets -- keep this comment\ndatasets:\n  # an existing note\n"

VIEW = """  os:
    from: adtte
    steps:
      - filter: "PARAMCD = 'OS'"
      - derive: {event: "1 - CNSR"}
    column_roles: {time: AVAL, event: event}
"""


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("STATRAILS_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("STATRAILS_DATASETS", raising=False)
    return tmp_path / "home"


@pytest.fixture
def xpt(tmp_path) -> Path:
    path = tmp_path / "adtte.xpt"
    pyreadstat.write_xport(pl.DataFrame({
        "USUBJID": [f"S{i:03d}" for i in range(8)] * 2,
        "PARAMCD": ["OS"] * 8 + ["PFS"] * 8,
        "AVAL": [10.0, 20, 30, 40, 50, 60, 70, 80] * 2,
        "CNSR": [0.0, 1, 0, 1, 0, 0, 1, 0] * 2,
    }), str(path), column_labels=["Subject", "Parameter", "Analysis value", "Censor"])
    return path


def run(capsys, *argv) -> tuple[int, str, str]:
    code = main(["data", *map(str, argv)])
    out = capsys.readouterr()
    return code, out.out, out.err


def test_init_appends_without_touching_existing_text(home, xpt, tmp_path, capsys):
    """#22: the old text, comments included, is a byte-for-byte prefix."""
    cfg = tmp_path / "datasets.yaml"
    cfg.write_bytes(HEADER.encode())
    code, out, _ = run(capsys, "init", xpt, "--datasets", cfg)
    assert code == 0, out
    new = cfg.read_bytes()
    assert new.startswith(HEADER.encode()) and len(new) > len(HEADER)
    assert "Added draft dataset 'adtte'" in out and "needs a person" in out
    assert "# column_roles: {subject_id: USUBJID, time: AVAL, event: CNSR}" in new.decode()


def test_init_refuses_existing_id(home, xpt, tmp_path, capsys):
    """#21: exit non-zero, file byte-for-byte unchanged."""
    cfg = tmp_path / "datasets.yaml"
    cfg.write_bytes(HEADER.encode())
    assert run(capsys, "init", xpt, "--datasets", cfg)[0] == 0
    before = cfg.read_bytes()
    code, _, err = run(capsys, "init", xpt, "--datasets", cfg)
    assert code != 0 and "already exists" in err
    assert cfg.read_bytes() == before


def test_init_refuses_the_shipped_file(home, xpt, capsys):
    before = DEFAULT_CONFIG.read_bytes()
    code, _, err = run(capsys, "init", xpt, "--datasets", DEFAULT_CONFIG)
    assert code == 2 and "shipped demo" in err
    assert DEFAULT_CONFIG.read_bytes() == before


def test_default_datasets_file(home, xpt, tmp_path, capsys, monkeypatch):
    """--datasets, then $STATRAILS_DATASETS, then ~/.statrails/datasets.yaml, then the shipped file."""
    assert datasets_path() == DEFAULT_CONFIG
    assert run(capsys, "init", xpt)[0] == 0  # creates ~/.statrails/datasets.yaml
    assert datasets_path() == home / "datasets.yaml"
    monkeypatch.setenv("STATRAILS_DATASETS", str(tmp_path / "env.yaml"))
    assert datasets_path() == tmp_path / "env.yaml"
    assert datasets_path(tmp_path / "cli.yaml") == tmp_path / "cli.yaml"


def test_check_prints_crosstab_and_confirm_flow(home, xpt, tmp_path, capsys):
    """#23 and #17 through the CLI: cross-tab, confirm, list, edit -> draft, export."""
    cfg = tmp_path / "datasets.yaml"
    assert run(capsys, "init", xpt, "--datasets", cfg)[0] == 0
    cfg.write_text(cfg.read_text(encoding="utf-8") + VIEW, encoding="utf-8")

    code, out, _ = run(capsys, "check", "os", "--datasets", cfg)
    assert code == 0, out
    lines = [line.split() for line in out.splitlines()]
    assert ["derived", "event", "=", "1", "-", "CNSR"] in lines
    assert ["CNSR", "event", "n"] in lines
    assert ["0.0", "1.0", "5"] in lines and ["1.0", "0.0", "3"] in lines
    assert "factor PARAMCD (inferred): OS, PFS" in out

    code, out, _ = run(capsys, "confirm", "os", "--by", "tester", "--datasets", cfg)
    assert code == 0 and "Confirmed 'os'" in out
    assert confirm.load(confirm.confirmations_path(cfg))["os"]["by"] == "tester"
    code, out, _ = run(capsys, "list", "--datasets", cfg)
    assert code == 0
    rows = {line.split()[0]: line.split()[1] for line in out.splitlines()[2:]}
    assert rows == {"adtte": "draft", "os": "confirmed"}

    cfg.write_text(cfg.read_text(encoding="utf-8").replace('"1 - CNSR"', '"1 - CNSR + 0"'), encoding="utf-8")
    code, out, _ = run(capsys, "check", "os", "--datasets", cfg)
    assert "== os (draft;" in out and "changed since confirmed" in out

    code, out, _ = run(capsys, "export", "os", tmp_path / "exp", "--datasets", cfg)
    assert code == 0
    contract = read_contract_json(tmp_path / "exp" / "contract.json")
    assert contract["hash"] in out and pl.read_parquet(tmp_path / "exp" / "data.parquet").height == 8


def test_check_reports_problem_and_skips_views(home, xpt, tmp_path, capsys):
    cfg = tmp_path / "datasets.yaml"
    assert run(capsys, "init", xpt, "--datasets", cfg)[0] == 0
    cfg.write_text(cfg.read_text(encoding="utf-8") + VIEW.replace("1 - CNSR", "1 - NOPE"), encoding="utf-8")
    code, out, _ = run(capsys, "check", "--datasets", cfg)
    assert code == 1
    assert "== os: PROBLEM" in out and "NOPE" in out
    assert "== adtte (draft;" in out
