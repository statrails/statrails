"""Repository and runtime locations, and tool-card loading."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLKITS_DIR = REPO_ROOT / "toolkits"
RUNTIME_R_DIR = REPO_ROOT / "runtime" / "R"


def statrails_home() -> Path:
    """Local state (dataset cache, logs): $STATRAILS_HOME or ~/.statrails."""
    return Path(os.environ.get("STATRAILS_HOME") or Path.home() / ".statrails")


def worker_cards_dir(cli_value: str | os.PathLike | None = None) -> Path:
    """--cards, then $STATRAILS_CARDS, then <repo>/toolkits."""
    value = cli_value or os.environ.get("STATRAILS_CARDS")
    return Path(value).resolve() if value else TOOLKITS_DIR


def rscript() -> str:
    exe = os.environ.get("STATRAILS_RSCRIPT") or shutil.which("Rscript")
    if not exe:
        raise RuntimeError("Rscript not found on PATH; set STATRAILS_RSCRIPT.")
    return exe


# The user's and the site's R profiles are skipped so a run depends only on the
# request and the data, not on whatever a profile loads or sets. .Renviron is
# still read, so library paths (R_LIBS_USER etc.) keep working.
RSCRIPT_FLAGS = ("--no-init-file", "--no-site-file")


def rscript_cmd() -> list[str]:
    """Rscript plus the isolation flags; append the script and its arguments."""
    return [rscript(), *RSCRIPT_FLAGS]


def load_cards(cards_dir: Path) -> dict[str, dict]:
    """All cards under <cards_dir>/<toolkit>/*.yaml, keyed by tool id."""
    cards = {}
    for path in sorted(Path(cards_dir).glob("*/*.yaml")):
        card = yaml.safe_load(path.read_text(encoding="utf-8"))
        cards[card["id"]] = card
    return cards
