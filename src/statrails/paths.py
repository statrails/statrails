"""Repository and runtime locations, and tool-card loading."""

from __future__ import annotations

import hashlib
import os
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


def load_cards(cards_dir: Path) -> dict[str, dict]:
    """All cards under <cards_dir>/<toolkit>/*.yaml, keyed by tool id.

    Raises roletypes.CardError for a card whose data roles are not typed or
    paired as the rules in roletypes.check_card require.
    """
    from statrails.roletypes import check_card

    cards = {}
    for path in sorted(Path(cards_dir).glob("*/*.yaml")):
        card = yaml.safe_load(path.read_text(encoding="utf-8"))
        check_card(card)
        cards[card["id"]] = card
    return cards


def card_sha256s(cards_dir: Path) -> dict[str, str]:
    """sha256 of each card file's bytes, keyed by tool id (for audit cards)."""
    out = {}
    for path in sorted(Path(cards_dir).glob("*/*.yaml")):
        raw = path.read_bytes()
        out[yaml.safe_load(raw.decode("utf-8"))["id"]] = "sha256:" + hashlib.sha256(raw).hexdigest()
    return out
