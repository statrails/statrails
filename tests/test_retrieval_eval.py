"""Retrieval per eval file (plan V4; V33 as revised 2026-12-09).

Each eval file is ranked against all toolkits' cards, as the server does;
run_eval.py also reports the file's own toolkit alone. Gates:
- survival recall@1 on its own cards stays exactly 0.64 (survival cards and
  the search method are unchanged);
- for every eval file, no answerable item ranks another toolkit's tool first
  (cross-toolkit confusion, e.g. a t-test for a survival question).
The all-cards recall is reported, not gated: other toolkits' cards shift
BM25 term weights, which reorders a toolkit's own tools (user decision
2026-12-09, replacing the all-cards >= 0.64 floor).
"""

import json
import re
import subprocess
import sys

import pytest

from statrails.paths import REPO_ROOT

EVAL_DIR = REPO_ROOT / "evals" / "retrieval"
SAVED = EVAL_DIR / "results" / "20261204-bm25.json"
METHOD = "bm25 title+aliases+desc"
EVAL_FILES = sorted(p.stem for p in EVAL_DIR.glob("*.yaml"))


def run_eval(stem: str) -> str:
    proc = subprocess.run([sys.executable, str(EVAL_DIR / "run_eval.py"), "--eval", stem],
                          capture_output=True, text=True, timeout=300)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout


def recall_at_1(out: str) -> tuple[str, str]:
    """(all toolkits, own toolkit only) recall@1 of the server's method."""
    line = next(ln for ln in out.splitlines() if ln.startswith(METHOD + " "))
    own = re.search(r"cards only \(\d+ cards\): " + re.escape(METHOD) + r" recall@1 (\S+)", out)
    assert own, out
    return line[len(METHOD):].split()[0], own.group(1)


@pytest.mark.parametrize("stem", EVAL_FILES)
def test_eval_file_runs_against_all_cards(stem):
    out = run_eval(stem)
    assert out.startswith(f"== {stem}.yaml: ")
    assert "cards (all toolkits)" in out
    all_cards, own = recall_at_1(out)
    assert float(all_cards) >= 0 and float(own) >= 0


def cross_toolkit(out: str) -> str:
    return re.search(r"^cross-toolkit rank-1 \(bm25 [^)]*\): (.*)$", out, flags=re.M).group(1)


@pytest.mark.parametrize("stem", EVAL_FILES)
def test_no_cross_toolkit_rank_1(stem):
    assert cross_toolkit(run_eval(stem)) == "0"


def test_survival_recall_at_1_on_own_cards():
    _, own = recall_at_1(run_eval("survival"))
    assert own == "0.64"
    saved = json.loads(SAVED.read_text(encoding="utf-8"))[METHOD]["recall@1"]
    assert f"{saved:.2f}" == "0.64"
