"""continuous.oneway_anova and continuous.kruskal_wallis (TK4 M3b): behaviour
the golden tests cannot express (traced calls, refusals and redirects, the
two-group cards' new redirects)."""

import json

import pytest

from statrails.paths import RUNTIME_R_DIR, TOOLKITS_DIR, load_cards

from conftest import run_r
from test_descriptive_tools import DRIVER

BIRTHWT = "transform(MASS::birthwt, race = factor(race, 1:3, c('white', 'black', 'other')), smoke = factor(smoke))"
FLAT = "data.frame(y = c(1, 1, 1, 2, 3, 4, 5, 6, 7), g = factor(rep(c('a', 'b', 'c'), each = 3)))"


def req(tool, roles, args=None):
    return {"tool_id": f"continuous.{tool}", "roles": roles, "args": args or {}, "na_action": "refuse"}


CASES = [
    {"name": "welch", "data": BIRTHWT, "req": req("oneway_anova", {"outcome": "bwt", "group": "race"})},
    {"name": "classic", "data": BIRTHWT,
     "req": req("oneway_anova", {"outcome": "bwt", "group": "race"}, {"var_equal": True})},
    {"name": "anova_two_groups", "data": BIRTHWT, "req": req("oneway_anova", {"outcome": "bwt", "group": "smoke"})},
    {"name": "anova_flat_group", "data": FLAT, "req": req("oneway_anova", {"outcome": "y", "group": "g"})},
    {"name": "kw", "data": BIRTHWT, "req": req("kruskal_wallis", {"outcome": "bwt", "group": "race"})},
    {"name": "kw_two_groups", "data": BIRTHWT, "req": req("kruskal_wallis", {"outcome": "bwt", "group": "smoke"})},
    {"name": "t_three_groups", "data": BIRTHWT, "req": req("mean_difference", {"outcome": "bwt", "group": "race"})},
    # logistf loads formula.tools, whose as.character.formula broke oneway.test
    # for the rest of the process (found by the golden harness, TK4 M3b)
    {"name": "welch_after_logistf", "data": f"{{loadNamespace('logistf'); {BIRTHWT}}}",
     "req": req("oneway_anova", {"outcome": "bwt", "group": "race"})},
    {"name": "w_three_groups", "data": BIRTHWT,
     "req": req("wilcoxon_rank_sum_hl", {"outcome": "bwt", "group": "race"})},
]


@pytest.fixture(scope="module")
def r_results(tmp_path_factory) -> dict:
    home = tmp_path_factory.mktemp("anova")
    script = home / "driver.R"
    script.write_text(DRIVER, encoding="utf-8")
    proc = run_r(script, [str(RUNTIME_R_DIR), str(TOOLKITS_DIR), json.dumps(CASES)], home=home, timeout=600)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


def ok(resp):
    assert resp.get("status") == "ok", resp
    return resp["outputs"]


def refused_with(resp, check, redirect):
    assert resp["status"] == "refused" and resp["check"] == check, resp
    assert redirect in json.dumps(resp), resp


def test_welch_is_the_default_and_traces_oneway_test(r_results):
    rows = ok(r_results["welch"])
    assert r_results["welch"]["implementation"]["calls"] == ["stats::oneway.test"]
    assert [r["group"] for r in rows] == ["white", "black", "other"]
    assert "not assuming equal variances" in rows[0]["method"]
    assert len({r["statistic"] for r in rows}) == 1  # the test repeats on every group row


def test_oneway_survives_formula_tools(r_results):
    """After logistf (formula.tools) is loaded, oneway_anova gives the same F."""
    assert ok(r_results["welch_after_logistf"])[0]["statistic"] == ok(r_results["welch"])[0]["statistic"]


def test_var_equal_gives_the_classic_f_with_integer_df(r_results):
    rows = ok(r_results["classic"])
    assert rows[0]["method"] == "One-way analysis of means" and rows[0]["df2"] == 189 - 3


def test_two_groups_redirect_to_the_two_group_owners(r_results):
    refused_with(r_results["anova_two_groups"], "n_levels", "continuous.mean_difference")
    refused_with(r_results["kw_two_groups"], "n_levels", "continuous.wilcoxon_rank_sum_hl")


def test_a_group_without_spread_is_refused(r_results):
    resp = r_results["anova_flat_group"]
    assert resp["status"] == "refused" and resp["check"] == "nonzero_variance", resp


def test_kruskal_wallis_traces_kruskal_test(r_results):
    rows = ok(r_results["kw"])
    assert r_results["kw"]["implementation"]["calls"] == ["stats::kruskal.test"]
    assert [r["n"] for r in rows] == [96, 26, 67]


def test_two_group_tools_now_redirect_three_groups(r_results):
    refused_with(r_results["t_three_groups"], "n_levels", "continuous.oneway_anova")
    refused_with(r_results["w_three_groups"], "n_levels", "continuous.kruskal_wallis")


def test_cards_ship_as_draft_and_redirect_cards_are_patched():
    cards = load_cards(TOOLKITS_DIR)
    for t in ("continuous.oneway_anova", "continuous.kruskal_wallis"):
        assert cards[t]["status"] == "draft"
    assert cards["continuous.mean_difference"]["version"] == "0.1.1"
    assert cards["continuous.wilcoxon_rank_sum_hl"]["version"] == "0.1.1"
