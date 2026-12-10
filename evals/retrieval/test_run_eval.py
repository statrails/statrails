"""Sanity tests for the retrieval metrics and the data-role filter.

Run from the repo root:  python -m pytest evals/retrieval   (or: python evals/retrieval/test_run_eval.py)
"""

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1] / "src"))

from statrails.search import eligible_tools, filter_reasons, load_cards  # noqa: E402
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


SURVIVAL = load_cards(HERE.parents[1] / "toolkits" / "survival")


def test_per_card_filter():
    """The per-card filter on the signatures the old role-set test used (it replaced available_roles)."""
    sig = {"columns": [
        {"name": "T", "role": "time"},
        {"name": "E", "role": "event"},
        {"name": "AGE", "type": "numeric"},
    ]}
    short = lambda ids: sorted(t.replace("survival.", "") for t in ids)  # noqa: E731
    assert short(eligible_tools(SURVIVAL, sig)) == ["cox_hr_unadjusted", "km_median", "km_survival_at_t", "ph_check", "rmst"]
    # Plan V15: one unmarked numeric column can't fill both exposure and covariate.
    reason = filter_reasons(SURVIVAL, sig)["survival.cox_hr_adjusted"]
    assert reason == "needs 2 distinct columns for exposure + covariate; dataset has 1 eligible (AGE)"
    assert filter_reasons(SURVIVAL, sig)["survival.logrank"] == "needs role(s) the dataset cannot supply: group"
    sig["columns"].append({"name": "ARM", "type": "factor", "levels": 2})
    assert "survival.cox_hr_adjusted" in eligible_tools(SURVIVAL, sig)
    assert "survival.logrank" in eligible_tools(SURVIVAL, sig)
    assert "survival.cuminc_at_t" not in eligible_tools(SURVIVAL, sig)  # no event_type column


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
    print("all tests passed")
