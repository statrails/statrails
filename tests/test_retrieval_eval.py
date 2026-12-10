"""Retrieval per eval file (plan V4; V33 as revised 2026-12-09).

Each eval file is ranked against all toolkits' cards, as the server does;
run_eval.py also reports the file's own toolkit alone. Gates:
- survival recall@1 on its own cards stays exactly 0.64 (survival cards and
  the search method are unchanged);
- for every eval file, with each item's `endpoint:` passed as search_tools'
  endpoint_columns, no answerable item ranks another toolkit's tool first
  (cross-toolkit confusion, e.g. a t-test for a survival question), except
  user-approved entries in KNOWN_CROSS_TOOLKIT, each naming the fix that
  removes it.
The all-cards recall is reported, not gated: other toolkits' cards shift
BM25 term weights, which reorders a toolkit's own tools (user decision
2026-12-09, replacing the all-cards >= 0.64 floor). The no-endpoint
fallback's cross-toolkit count is reported, not gated (endpoint-filter plan).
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


# Known cross-toolkit flips, allowed until the fix named in the reason lands.
# Each entry needs the user's approval; remove it when the fix merges.
# (c005 was removed when the endpoint filter landed.)
KNOWN_CROSS_TOOLKIT: dict[tuple[str, str], str] = {}


def cross_toolkit_ids(out: str, label: str = ", with endpoints") -> set[str]:
    """Item ids whose rank-1 tool is from another toolkit, from run_eval.py's report line."""
    m = re.search(r"^cross-toolkit rank-1 \(bm25 [^)]*" + re.escape(label) + r"\): (\d+)(.*)$", out, flags=re.M)
    assert m, out
    ids = set(re.findall(r"'(\w+): ", m.group(2)))
    assert len(ids) == int(m.group(1)), m.group(0)
    return ids


@pytest.mark.parametrize("stem", EVAL_FILES)
def test_no_cross_toolkit_rank_1(stem):
    flipped = cross_toolkit_ids(run_eval(stem))
    known = {i for (s, i) in KNOWN_CROSS_TOOLKIT if s == stem}
    assert not flipped - known, f"new cross-toolkit rank-1 items: {sorted(flipped - known)}"


def test_known_cross_toolkit_entries_exist():
    for stem, item in KNOWN_CROSS_TOOLKIT:
        text = (EVAL_DIR / f"{stem}.yaml").read_text(encoding="utf-8")
        assert f"id: {item}\n" in text, (stem, item)


def test_survival_recall_at_1_on_own_cards():
    _, own = recall_at_1(run_eval("survival"))
    assert own == "0.64"
    saved = json.loads(SAVED.read_text(encoding="utf-8"))[METHOD]["recall@1"]
    assert f"{saved:.2f}" == "0.64"


# Categorical floor (TK3 plan Q7): measured at M6 (2026-12-09) on the
# categorical cards alone with endpoints, recall@1 0.71 (results/
# 20261209-categorical-bm25.json), minus a 0.05 margin. Own-cards, because
# the all-cards number moves when other toolkits add cards (reported only).
CATEGORICAL_MEASURED = 0.71
CATEGORICAL_FLOOR = round(CATEGORICAL_MEASURED - 0.05, 2)


def test_categorical_recall_at_1_floor():
    out = run_eval("categorical")
    m = re.search(r"categorical cards only \(\d+ cards\): " + re.escape(METHOD)
                  + r", with endpoints recall@1 (\S+)", out)
    assert m, out
    assert float(m.group(1)) >= CATEGORICAL_FLOOR
    saved = json.loads((EVAL_DIR / "results" / "20261209-categorical-bm25.json").read_text(encoding="utf-8"))
    own = saved[f"categorical cards only: {METHOD}, with endpoints"]["recall@1"]
    assert f"{own:.2f}" == f"{CATEGORICAL_MEASURED:.2f}"
