"""Runs the R golden harness (runtime/R/tests/run_golden.R) from pytest."""

import re
import subprocess

from statrails.paths import RUNTIME_R_DIR, TOOLKITS_DIR, load_cards, rscript_cmd

HARNESS = RUNTIME_R_DIR / "tests" / "run_golden.R"


def run_harness(cards_dir=None):
    cmd = [*rscript_cmd(), str(HARNESS)]
    if cards_dir is not None:
        cmd += ["--cards", str(cards_dir)]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=600)


def test_golden_tests_pass():
    """Verification #1 and #3: every golden test passes; no card passes vacuously."""
    proc = run_harness()
    out = proc.stdout
    assert proc.returncode == 0, out + proc.stderr
    n_tests = sum(len(c["golden_tests"]) for c in load_cards(TOOLKITS_DIR).values())
    assert f"{n_tests} test(s), 0 failed." in out
    assert "no numeric comparison" not in out
    numeric = {}
    for card_id, n in re.findall(r"^PASS  (\S+) :: .*, (\d+) numeric\)$", out, flags=re.M):
        numeric[card_id] = numeric.get(card_id, 0) + int(n)
    assert len(numeric) == 11 and all(n > 0 for n in numeric.values()), numeric


def test_golden_detects_one_percent_change(cards_copy):
    """Verification #2: an expected value changed by 1% fails and names the test."""
    path = cards_copy / "survival" / "logrank.yaml"
    text = path.read_text(encoding="utf-8")
    assert "statistic: 10.326742" in text
    path.write_text(text.replace("statistic: 10.326742", f"statistic: {10.326742 * 1.01:.6f}"), encoding="utf-8")
    proc = run_harness(cards_copy)
    assert proc.returncode != 0
    assert "FAIL  survival.logrank :: lung by sex, unstratified" in proc.stdout
