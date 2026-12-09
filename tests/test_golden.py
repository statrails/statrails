"""Runs the R golden harness (runtime/R/tests/run_golden.R) from pytest."""

import re
import tempfile
from pathlib import Path

from statrails.paths import RUNTIME_R_DIR, TOOLKITS_DIR, load_cards

from conftest import run_r

HARNESS = RUNTIME_R_DIR / "tests" / "run_golden.R"


def run_harness(cards_dir=None):
    args = ["--cards", str(cards_dir)] if cards_dir is not None else []
    with tempfile.TemporaryDirectory(prefix="statrails-golden-", ignore_cleanup_errors=True) as home:
        return run_r(HARNESS, args, home=Path(home))


def test_golden_tests_pass():
    """Verification #1 and #3: every golden test passes; no card passes vacuously."""
    proc = run_harness()
    out = proc.stdout
    assert proc.returncode == 0, out + proc.stderr
    cards = load_cards(TOOLKITS_DIR)
    n_tests = sum(len(c["golden_tests"]) for c in cards.values())
    assert f"{n_tests} test(s), 0 failed." in out
    assert "no numeric comparison" not in out
    numeric = {}
    for card_id, n in re.findall(r"^PASS  (\S+) :: .*, (\d+) numeric\)$", out, flags=re.M):
        numeric[card_id] = numeric.get(card_id, 0) + int(n)
    assert set(numeric) == set(cards) and all(n > 0 for n in numeric.values()), numeric


def test_golden_detects_one_percent_change(cards_copy):
    """Verification #2: an expected value changed by 1% fails and names the test."""
    path = cards_copy / "survival" / "logrank.yaml"
    text = path.read_text(encoding="utf-8")
    assert "statistic: 10.326742" in text
    path.write_text(text.replace("statistic: 10.326742", f"statistic: {10.326742 * 1.01:.6f}"), encoding="utf-8")
    proc = run_harness(cards_copy)
    assert proc.returncode != 0
    assert "FAIL  survival.logrank :: lung by sex, unstratified" in proc.stdout
