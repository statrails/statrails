import os
import shutil
import subprocess
from pathlib import Path

import pytest

from statrails.paths import TOOLKITS_DIR
from statrails.worker.runtimes import r_runtime


@pytest.fixture(scope="session")
def statrails_home(tmp_path_factory) -> Path:
    """An isolated STATRAILS_HOME for the whole test session."""
    home = tmp_path_factory.mktemp("statrails_home")
    old = os.environ.get("STATRAILS_HOME")
    os.environ["STATRAILS_HOME"] = str(home)
    yield home
    if old is None:
        os.environ.pop("STATRAILS_HOME", None)
    else:
        os.environ["STATRAILS_HOME"] = old


@pytest.fixture(scope="session")
def prepared(statrails_home):
    """lung and mgus2 prepared once per session from the shipped datasets.yaml."""
    from statrails.worker.datasets import prepare_all

    return prepare_all(cache_dir=statrails_home / "cache")


@pytest.fixture
def cards_copy(tmp_path) -> Path:
    """A writable copy of toolkits/ (for card-version and golden-mismatch tests)."""
    dest = tmp_path / "cards"
    shutil.copytree(TOOLKITS_DIR, dest)
    return dest


def run_r(script, args=(), *, home: Path, input: str | None = None, timeout: float = 600, expr: bool = False):
    """Run an R script (or `-e` expression) exactly as the worker launches R."""
    rt = r_runtime()
    spec = rt.launch_spec_expr(script, args, home=home) if expr else rt.launch_spec(script, args, home=home)
    return subprocess.run(spec.argv, env=spec.env, cwd=spec.cwd, input=input, capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=timeout)


def bump_card_version(cards_dir: Path, tool: str = "km_median", new: str = "0.1.1") -> None:
    path = cards_dir / "survival" / f"{tool}.yaml"
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("version: 0.1.0", f"version: {new}", 1), encoding="utf-8")
