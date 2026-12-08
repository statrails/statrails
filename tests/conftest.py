import os
import shutil
from pathlib import Path

import pytest

from statrails.paths import TOOLKITS_DIR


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


def bump_card_version(cards_dir: Path, tool: str = "km_median", new: str = "0.1.1") -> None:
    path = cards_dir / "survival" / f"{tool}.yaml"
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("version: 0.1.0", f"version: {new}", 1), encoding="utf-8")
