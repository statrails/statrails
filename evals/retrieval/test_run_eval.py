"""Sanity tests for the retrieval metrics and the data-role filter.

Run from the repo root:  python -m pytest evals/retrieval   (or: python evals/retrieval/test_run_eval.py)
"""

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1] / "src"))

from statrails.search import available_roles  # noqa: E402
from run_eval import auc, confused, first_hit_rank, ndcg_at, random_recall_at  # noqa: E402

G = {"a": 2, "b": 1}


def test_ndcg():
    assert ndcg_at(["a", "b", "c"], G, 5) == 1.0
    assert 0 < ndcg_at(["b", "a"], G, 5) < 1


def test_first_hit_rank_counts_grade_2_only():
    assert first_hit_rank(["c", "b", "a"], G) == 3


def test_confusion():
    item = {"relevant": [{"tool": "a", "grade": 2}], "must_not": ["x"]}
    assert confused(["x", "a"], item) is True
    assert confused(["a", "x"], item) is False
    # Unanswerable items: only a must_not tool at rank 1 counts.
    assert confused(["y", "x"], {"relevant": [], "must_not": ["x"]}) is False
    assert confused(["x", "y"], {"relevant": [], "must_not": ["x"]}) is True
    assert confused(["a"], {"relevant": [{"tool": "a", "grade": 2}]}) is None


def test_auc():
    assert auc([2, 3], [1]) == 1.0
    assert auc([1], [1]) == 0.5


def test_random_recall():
    assert abs(random_recall_at(1, 8, 1) - 1 / 8) < 1e-12
    assert abs(random_recall_at(3, 8, 1) - 3 / 8) < 1e-12
    assert random_recall_at(3, 3, 1) == 1.0


def test_available_roles():
    sig = {"columns": [
        {"name": "T", "role": "time"},
        {"name": "E", "role": "event"},
        {"name": "AGE", "type": "numeric"},
    ]}
    assert available_roles(sig) == {"time", "event", "exposure"}
    sig["columns"].append({"name": "ARM", "type": "factor", "levels": 2})
    assert available_roles(sig) == {"time", "event", "exposure", "group", "strata", "covariate"}


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
    print("all tests passed")
