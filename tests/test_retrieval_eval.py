"""Verification #15: the package move left retrieval results unchanged."""

import json
import subprocess
import sys

from statrails.paths import REPO_ROOT

SAVED = REPO_ROOT / "evals" / "retrieval" / "results" / "20261204-bm25.json"
METHOD = "bm25 title+aliases+desc"


def test_recall_at_1_unchanged():
    proc = subprocess.run([sys.executable, str(REPO_ROOT / "evals" / "retrieval" / "run_eval.py")],
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    line = next(l for l in proc.stdout.splitlines() if l.startswith(METHOD + " "))
    recall_at_1 = line[len(METHOD):].split()[0]
    assert recall_at_1 == "0.64"
    saved = json.loads(SAVED.read_text(encoding="utf-8"))[METHOD]["recall@1"]
    assert f"{saved:.2f}" == "0.64"
