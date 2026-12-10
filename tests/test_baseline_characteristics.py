"""descriptive.baseline_characteristics (TK4 M4): the composing "Table 1" tool.

The golden tests carry the tableone / formula references and
test_export_scripts.py runs the exported script of each golden run (composed
and available_case runs included). This file checks that every number equals
the subtool's own output (tolerance 0), the 0/1 -> categorical rule, display
rounding, SMD placement, the collapsed implementation record and refusals
passed through from a subtool.
"""

import json

import pytest

from statrails.paths import RUNTIME_R_DIR, TOOLKITS_DIR

from conftest import run_r
from test_descriptive_tools import DRIVER

BIRTHWT = ("transform(MASS::birthwt, smoke = factor(smoke, 0:1, c('no', 'yes')), "
           "race = factor(race, 1:3, c('white', 'black', 'other')))")
# numeric 0/1 (flag), logical (ok) and a 2-decimal numeric (score)
SYNTH = ("data.frame(arm = factor(rep(c('A', 'B'), each = 6)), flag = c(0, 1, 1, 0, 0, 1, 1, 1, 1, 0, 1, 1), "
         "ok = c(TRUE, FALSE, TRUE, TRUE, TRUE, FALSE, TRUE, TRUE, FALSE, TRUE, TRUE, TRUE), "
         "score = c(1.25, 2.5, 3.75, 1.5, 2.25, 3.05, 2.75, 3.25, 1.95, 2.85, 3.15, 2.05))")


def req(tool, roles, args=None, na_action="refuse"):
    return {"tool_id": tool, "roles": roles, "args": args or {}, "na_action": na_action}


BC = "descriptive.baseline_characteristics"
CASES = [
    {"name": "bc", "data": BIRTHWT, "req": req(BC, {"variable": ["age", "race", "ht"], "group": "smoke"},
                                               {"p_values": "parametric", "smd": True})},
    {"name": "summ_age", "data": BIRTHWT, "req": req("descriptive.summary_continuous", {"variable": "age", "group": "smoke"})},
    {"name": "summ_race", "data": BIRTHWT, "req": req("descriptive.summary_categorical", {"variable": "race", "group": "smoke"})},
    {"name": "t_age", "data": BIRTHWT, "req": req("continuous.mean_difference", {"outcome": "age", "group": "smoke"})},
    {"name": "smd_age", "data": BIRTHWT,
     "req": req("descriptive.standardized_mean_difference", {"variable": ["age", "race", "ht"], "group": "smoke"})},
    {"name": "synth", "data": SYNTH, "req": req(BC, {"variable": ["flag", "ok", "score"], "group": "arm"},
                                                {"p_values": "nonparametric"})},
    {"name": "no_group", "data": BIRTHWT, "req": req(BC, {"variable": ["age", "race"]}, {"continuous_stats": "mean_sd"})},
    {"name": "three_groups_smd", "data": BIRTHWT,
     "req": req(BC, {"variable": "age", "group": "race"}, {"smd": True, "continuous_stats": "mean_sd"})},
    {"name": "subtool_refuses", "data": "data.frame(y = c(1, 2, 3), g = factor(c('a', 'b', 'b')))",
     "req": req(BC, {"variable": "y", "group": "g"}, {"p_values": "parametric"})},
]


@pytest.fixture(scope="module")
def r_results(tmp_path_factory) -> dict:
    home = tmp_path_factory.mktemp("bc")
    script = home / "driver.R"
    script.write_text(DRIVER, encoding="utf-8")
    proc = run_r(script, [str(RUNTIME_R_DIR), str(TOOLKITS_DIR), json.dumps(CASES)], home=home, timeout=600)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


def ok(resp):
    assert resp.get("status") == "ok", resp
    return resp["outputs"]


def rows(resp, **match):
    return [r for r in ok(resp) if all(r.get(k) == v for k, v in match.items())]


def test_every_number_is_the_subtools_own(r_results):
    """Tolerance 0: the same code path as the single-purpose tools."""
    bc = r_results["bc"]
    for s in ok(r_results["summ_age"]):
        (b,) = rows(bc, variable="age", group=s["group"], stat="mean (SD)")
        for col in ("n", "n_missing", "mean", "sd", "median", "q1", "q3", "min", "max"):
            assert b[col] == s[col], col
    for s in ok(r_results["summ_race"]):
        (b,) = rows(bc, variable="race", group=s["group"], level=s["level"])
        assert (b["count"], b["percent"], b["n"]) == (s["count"], s["percent"], s["n"])
    t = ok(r_results["t_age"])[0]
    assert {r["p_value"] for r in rows(bc, variable="age")} == {t["p_value"]}
    smd = {r["variable"]: r["smd"] for r in ok(r_results["smd_age"])}
    for var in ("age", "race", "ht"):
        assert {r["smd"] for r in rows(bc, variable=var)} == {smd[var]}


def test_implementation_lists_each_subtool_once_with_its_count(r_results):
    subs = {s["tool_id"]: s for s in r_results["bc"]["implementation"]["subtools"]}
    assert subs["descriptive.summary_continuous"]["n_calls"] == 1
    assert subs["descriptive.summary_categorical"]["n_calls"] == 2  # race, ht
    assert subs["categorical.association_test"]["n_calls"] == 2
    assert subs["descriptive.standardized_mean_difference"]["n_calls"] == 3
    assert r_results["bc"]["implementation"]["calls"] == []  # no calls of its own


def test_numeric_01_and_logical_are_categorical(r_results):
    resp = r_results["synth"]
    assert [r["level"] for r in rows(resp, variable="flag", group="A")] == ["0", "1"]
    assert [r["level"] for r in rows(resp, variable="ok", group="A")] == ["FALSE", "TRUE"]
    assert all(r["p_method"].startswith("Fisher") for r in rows(resp, variable="flag"))  # small expected counts
    assert all("Wilcoxon" in r["p_method"] for r in rows(resp, variable="score"))


def test_display_rounds_one_decimal_beyond_the_data(r_results):
    (age,) = rows(r_results["bc"], variable="age", group="no", stat="mean (SD)")
    assert age["display"] == "23.4 (5.5)"  # integer data: 1 decimal
    (score,) = rows(r_results["synth"], variable="score", group="A", stat="mean (SD)")
    assert score["display"].count(".") == 2 and len(score["display"].split(" ")[0].split(".")[1]) == 3  # 2 -> 3
    (race,) = rows(r_results["bc"], variable="race", group="yes", level="white")
    assert race["display"] == "52 (70.3%)"


def test_no_group_gives_overall_rows_only(r_results):
    assert {r["group"] for r in ok(r_results["no_group"])} == {"Overall"}


def test_three_groups_put_each_smd_on_its_groups_rows(r_results):
    out = ok(r_results["three_groups_smd"])
    by_group = {r["group"]: r["smd"] for r in out}
    assert by_group["white"] is None and by_group["Overall"] is None
    assert by_group["black"] == pytest.approx(-0.510924244143688, abs=1e-12)
    assert by_group["other"] == pytest.approx(-0.371363603620331, abs=1e-12)


def test_a_subtool_refusal_becomes_the_parents(r_results):
    resp = r_results["subtool_refuses"]
    assert resp["status"] == "refused" and resp["subtool"] == "continuous.mean_difference", resp
