"""Descriptive toolkit M2-M3 tools: behaviour the golden tests cannot express.

The golden tests carry the published, textbook and cross-package values;
test_export_scripts.py checks that each exported script reproduces them.
This file covers traced calls, the visit refusal, per-visit summaries,
available_case counts and card structure. R cases run in one R process
against the shipped cards.
"""

import json

import pytest

from statrails.paths import RUNTIME_R_DIR, TOOLKITS_DIR, load_cards
from statrails.server.validation import ValidationError, validate_run

from conftest import run_r

M2 = ["summary_continuous", "summary_categorical", "correlation"]
M3 = ["standardized_mean_difference", "shift_table"]

DRIVER = r"""
args <- commandArgs(trailingOnly = TRUE)
STATRAILS_RUNTIME_DIR <- args[1]
source(file.path(STATRAILS_RUNTIME_DIR, "run_tool.R"))
cards_dir <- args[2]
cases <- jsonlite::fromJSON(args[3], simplifyVector = FALSE)
out <- list()
for (case in cases) {
  data <- eval(parse(text = case$data), envir = globalenv())
  out[[case$name]] <- tryCatch(run_request(case$req, data, cards_dir),
                               error = function(e) list(r_error = conditionMessage(e)))
}
cat(to_json(out))
"""

FEV = "mmrm::fev_data"
LUNG = "transform(survival::lung, sex = factor(sex, 1:2, c('Male', 'Female')))"
BIRTHWT = ("transform(MASS::birthwt, smoke = factor(smoke, 0:1, c('no', 'yes')), "
           "race = factor(race, 1:3, c('white', 'black', 'other')))")
FEV_SHIFT = ("transform(mmrm::fev_data, FEV1_CAT = cut(FEV1, c(-Inf, 35, 45, Inf), right = FALSE, "
             "labels = c('low', 'mid', 'high')))")
FEV_MARKED = {"id": "fev", "column_roles": {"visit": "AVISIT", "subject_id": "USUBJID"}}


def req(tool, roles, args=None, na_action="refuse", dataset=None):
    r = {"tool_id": f"descriptive.{tool}", "roles": roles, "args": args or {}, "na_action": na_action}
    if dataset:
        r["dataset"] = dataset
    return r


CASES = [
    {"name": "cont_plain", "data": BIRTHWT, "req": req("summary_continuous", {"variable": "age"})},
    {"name": "cont_ci_mean", "data": BIRTHWT, "req": req("summary_continuous", {"variable": "age"}, {"ci": "mean"})},
    {"name": "cont_ci_median", "data": BIRTHWT,
     "req": req("summary_continuous", {"variable": "age"}, {"ci": "median"})},
    {"name": "cont_grouped", "data": BIRTHWT,
     "req": req("summary_continuous", {"variable": ["age", "lwt"], "group": "smoke"})},
    {"name": "cont_grouped_no_overall", "data": BIRTHWT,
     "req": req("summary_continuous", {"variable": "age", "group": "smoke"}, {"overall": False})},
    {"name": "fev_visit_unbound", "data": FEV,
     "req": req("summary_continuous", {"variable": "FEV1"}, dataset=FEV_MARKED)},
    {"name": "fev_by_visit", "data": FEV,
     "req": req("summary_continuous", {"variable": "FEV1", "visit": "AVISIT"}, na_action="available_case",
                dataset=FEV_MARKED)},
    {"name": "lung_available", "data": LUNG,
     "req": req("summary_continuous", {"variable": ["wt.loss", "meal.cal"]}, na_action="available_case")},
    {"name": "lung_complete", "data": LUNG,
     "req": req("summary_continuous", {"variable": ["wt.loss", "meal.cal"]}, na_action="complete_case")},
    {"name": "cat_grouped", "data": BIRTHWT,
     "req": req("summary_categorical", {"variable": "race", "group": "smoke"})},
    {"name": "cat_all_denominator", "data": "transform(survival::lung, ecog = factor(ph.ecog))",
     "req": req("summary_categorical", {"variable": "ecog"}, {"denominator": "all"}, na_action="available_case")},
    {"name": "cor_pearson", "data": BIRTHWT, "req": req("correlation", {"variable": ["age", "lwt", "bwt"]})},
    {"name": "cor_spearman_grouped", "data": BIRTHWT,
     "req": req("correlation", {"variable": ["age", "lwt"], "group": "smoke"}, {"method": "spearman", "exact": False})},
    {"name": "cor_one_variable", "data": BIRTHWT, "req": req("correlation", {"variable": "age"})},
    {"name": "smd_numeric", "data": BIRTHWT,
     "req": req("standardized_mean_difference", {"variable": ["age", "lwt"], "group": "smoke"})},
    {"name": "smd_categorical", "data": BIRTHWT,
     "req": req("standardized_mean_difference", {"variable": ["race", "ht"], "group": "smoke"})},
    {"name": "smd_mixed", "data": BIRTHWT,
     "req": req("standardized_mean_difference", {"variable": ["age", "race"], "group": "smoke"})},
    {"name": "smd_bad_reference", "data": BIRTHWT,
     "req": req("standardized_mean_difference", {"variable": "age", "group": "smoke"}, {"reference": "maybe"})},
    {"name": "smd_available", "data": LUNG,
     "req": req("standardized_mean_difference", {"variable": ["wt.loss", "meal.cal"], "group": "sex"},
                na_action="available_case")},
    {"name": "shift_fev", "data": FEV_SHIFT,
     "req": req("shift_table", {"subject_id": "USUBJID", "visit": "AVISIT", "outcome": "FEV1_CAT", "group": "ARMCD"},
                {"levels": ["VIS1", "VIS4"]}, na_action="complete_case", dataset=FEV_MARKED)},
    {"name": "shift_fev_refuse", "data": FEV_SHIFT,
     "req": req("shift_table", {"subject_id": "USUBJID", "visit": "AVISIT", "outcome": "FEV1_CAT"},
                {"levels": ["VIS1", "VIS4"]}, dataset=FEV_MARKED)},
    {"name": "shift_group_changes", "data": ("data.frame(id = c(1, 1, 2, 2), visit = factor(rep(c('a', 'b'), 2)), "
                                             "arm = c('x', 'y', 'x', 'x'), grade = factor(c('lo', 'hi', 'lo', 'lo')))"),
     "req": req("shift_table", {"subject_id": "id", "visit": "visit", "outcome": "grade", "group": "arm"})},
]


@pytest.fixture(scope="module")
def r_results(tmp_path_factory) -> dict:
    home = tmp_path_factory.mktemp("desctools")
    script = home / "driver.R"
    script.write_text(DRIVER, encoding="utf-8")
    proc = run_r(script, [str(RUNTIME_R_DIR), str(TOOLKITS_DIR), json.dumps(CASES)], home=home, timeout=600)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


def ok(resp: dict) -> list[dict]:
    assert resp.get("status") == "ok", resp
    return resp["outputs"]


def calls(resp: dict) -> set[str]:
    return set(resp["implementation"]["calls"])


# ------------------------------------------------------------------ cards

@pytest.fixture(scope="module")
def cards() -> dict:
    return {k: v for k, v in load_cards(TOOLKITS_DIR).items() if k.startswith("descriptive.")}


def test_cards_ship_as_draft(cards):
    assert {f"descriptive.{t}" for t in M2 + M3} <= set(cards)
    assert all(cards[f"descriptive.{t}"]["status"] == "draft" for t in M2 + M3)


@pytest.mark.parametrize("tool", M2 + M3)
def test_card_has_an_independent_golden(cards, tool):
    sources = {t.get("source") for t in cards[f"descriptive.{tool}"]["golden_tests"]}
    assert sources & {"published", "textbook", "cross_package"}, sources


@pytest.mark.parametrize("tool", M2 + ["standardized_mean_difference"])
def test_card_takes_variable(cards, tool):
    assert "variable" in cards[f"descriptive.{tool}"]["data_roles"]["required"]


@pytest.mark.parametrize("tool", M2 + M3)
def test_output_columns_are_strings(cards, tool):
    """YAML 1.1 reads a bare n / y as a boolean in R: card names must be quoted."""
    for out in cards[f"descriptive.{tool}"]["outputs"]:
        assert isinstance(out["name"], str), out


# ------------------------------------------------------------------ summary_continuous

def test_plain_summary_traces_sd_and_quantile_only(r_results):
    resp = r_results["cont_plain"]
    (row,) = ok(resp)
    assert calls(resp) == {"stats::sd", "stats::quantile"}
    assert row["n"] == 189 and "lcl" not in row


def test_ci_mean_traces_t_test(r_results):
    assert "stats::t.test" in calls(r_results["cont_ci_mean"])
    assert "DescTools::MedianCI" not in calls(r_results["cont_ci_mean"])


def test_ci_median_traces_median_ci(r_results):
    resp = r_results["cont_ci_median"]
    (row,) = ok(resp)
    assert "DescTools::MedianCI" in calls(resp)
    assert row["lcl"] <= row["median"] <= row["ucl"]


def test_grouped_rows_are_variable_by_group_plus_overall(r_results):
    rows = ok(r_results["cont_grouped"])
    assert [(r["variable"], r["group"]) for r in rows] == [
        ("age", "no"), ("age", "yes"), ("age", "Overall"), ("lwt", "no"), ("lwt", "yes"), ("lwt", "Overall")]
    assert rows[0]["n"] + rows[1]["n"] == rows[2]["n"] == 189


def test_overall_false_drops_the_overall_row(r_results):
    assert [r["group"] for r in ok(r_results["cont_grouped_no_overall"])] == ["no", "yes"]


def test_visit_marked_dataset_refuses_an_unbound_visit_in_r(r_results):
    resp = r_results["fev_visit_unbound"]
    # the R guard is an error, as in test_repeated_measures (the server refuses first)
    assert resp["status"] == "error" and resp["reason"] == "repeated_measures", resp


def test_fev_summary_by_visit_reports_each_visit(r_results):
    rows = ok(r_results["fev_by_visit"])
    assert [r["visit"] for r in rows] == ["VIS1", "VIS2", "VIS3", "VIS4"]
    assert [r["n"] for r in rows] == [134, 140, 129, 134]  # non-missing FEV1 per visit (of 200)
    assert all(r["n"] + r["n_missing"] == 200 for r in rows)


def test_available_case_keeps_each_variables_own_n(r_results):
    a = {r["variable"]: r for r in ok(r_results["lung_available"])}
    c = {r["variable"]: r for r in ok(r_results["lung_complete"])}
    assert a["wt.loss"]["n"] == 228 - 14 and a["meal.cal"]["n"] == 228 - 47
    assert a["wt.loss"]["n_missing"] == 14
    # complete_case keeps only rows with both: the same n for both variables
    assert c["wt.loss"]["n"] == c["meal.cal"]["n"] < a["meal.cal"]["n"]
    assert r_results["lung_complete"]["n_dropped"] > 0 and r_results["lung_available"]["n_dropped"] == 0


# ------------------------------------------------------------------ summary_categorical

def test_categorical_percent_sums_to_100_per_group(r_results):
    resp = r_results["cat_grouped"]
    assert calls(resp) == {"base::table"}
    by_group: dict = {}
    for r in ok(resp):
        by_group.setdefault(r["group"], []).append(r["percent"])
    assert set(by_group) == {"no", "yes", "Overall"}
    for pct in by_group.values():
        assert sum(pct) == pytest.approx(100)


def test_denominator_all_adds_a_missing_row(r_results):
    rows = ok(r_results["cat_all_denominator"])
    assert rows[-1]["level"] == "Missing" and rows[-1]["count"] == 1
    assert sum(r["percent"] for r in rows) == pytest.approx(100)


# ------------------------------------------------------------------ correlation

def test_pearson_gives_every_pair_once(r_results):
    resp = r_results["cor_pearson"]
    rows = ok(resp)
    assert calls(resp) == {"stats::cor.test"}
    assert [(r["variable1"], r["variable2"]) for r in rows] == [("age", "lwt"), ("age", "bwt"), ("lwt", "bwt")]
    assert all(r["lcl"] < r["estimate"] < r["ucl"] for r in rows)


def test_rank_correlation_has_no_ci_and_runs_per_group(r_results):
    """Grouped: one row per group and no pooled Overall row (pooling groups can mislead)."""
    rows = ok(r_results["cor_spearman_grouped"])
    assert [r["group"] for r in rows] == ["no", "yes"]
    assert all(r.get("lcl") is None and r["method"] == "spearman" for r in rows)


def test_one_variable_is_refused_by_n_columns(r_results):
    resp = r_results["cor_one_variable"]
    assert resp["status"] == "refused" and resp["check"] == "n_columns", resp


# ------------------------------------------------------------------ standardized_mean_difference

def test_numeric_smd_traces_var_not_smd(r_results):
    """smd::smd divides by n; numeric SMDs use Austin's sample variances (user decision)."""
    resp = r_results["smd_numeric"]
    rows = ok(resp)
    assert calls(resp) == {"stats::var"}
    assert [r["type"] for r in rows] == ["continuous", "continuous"]


def test_categorical_smd_traces_smd_only(r_results):
    resp = r_results["smd_categorical"]
    rows = ok(resp)
    assert calls(resp) == {"smd::smd"}
    assert all(r["type"] == "categorical" for r in rows)  # ht is numeric 0/1: categorical


def test_mixed_variables_trace_both(r_results):
    assert calls(r_results["smd_mixed"]) == {"stats::var", "smd::smd"}


def test_unknown_reference_is_invalid(r_results):
    resp = r_results["smd_bad_reference"]
    assert resp["status"] == "error" and resp["reason"] == "invalid_arguments", resp


def test_smd_available_case_uses_each_variables_rows(r_results):
    rows = {r["variable"]: r for r in ok(r_results["smd_available"])}
    assert rows["wt.loss"]["n_group"] + rows["wt.loss"]["n_reference"] == 228 - 14
    assert rows["meal.cal"]["n_group"] + rows["meal.cal"]["n_reference"] == 228 - 47


# ------------------------------------------------------------------ shift_table

def test_fev_shift_by_arm(r_results):
    resp = r_results["shift_fev"]
    rows = ok(resp)
    assert calls(resp) == {"base::table"}
    assert {r["group"] for r in rows} == {"PBO", "TRT"}
    assert len(rows) == 2 * 3 * 3  # every first x second cell, zeros included
    for g in ("PBO", "TRT"):
        mine = [r for r in rows if r["group"] == g]
        assert sum(r["count"] for r in mine) == mine[0]["n_pairs"]
        for first in ("low", "mid", "high"):
            pct = [r["percent"] for r in mine if r["first"] == first and r["percent"] is not None]
            if pct:
                assert sum(pct) == pytest.approx(100)
    assert resp["n_dropped"] > 0


def test_fev_shift_with_missed_visits_needs_a_decision(r_results):
    resp = r_results["shift_fev_refuse"]
    assert resp["status"] == "needs_decision", resp


def test_group_changing_between_visits_is_invalid(r_results):
    resp = r_results["shift_group_changes"]
    assert resp["status"] == "error" and resp["reason"] == "invalid_data", resp
    assert "must not change" in resp["message"]


# ------------------------------------------------------------------ server validation

@pytest.fixture(scope="module")
def fev_meta(prepared) -> dict:
    return prepared["fev"].metadata


@pytest.mark.parametrize("tool", ["summary_continuous", "summary_categorical"])
def test_server_refuses_unbound_visit_on_fev(cards, fev_meta, tool):
    variable = "FEV1" if tool == "summary_continuous" else "RACE"
    with pytest.raises(ValidationError) as e:
        validate_run(cards[f"descriptive.{tool}"], fev_meta, {"variable": variable}, {}, "refuse")
    assert e.value.reason == "repeated_measures"
    assert "AVISIT" in str(e.value)


def test_server_accepts_bound_visit_on_fev(cards, fev_meta):
    roles = validate_run(cards["descriptive.summary_continuous"], fev_meta,
                         {"variable": "FEV1", "visit": "AVISIT", "group": "ARMCD"}, {}, "available_case")
    assert roles["visit"] == ["AVISIT"]


def test_fev_shift_dataset_marks_visit_and_has_the_category(prepared):
    meta = prepared["fev_shift"].metadata
    cols = {c["name"]: c for c in meta["columns"]}
    assert cols["AVISIT"].get("role") == "visit" and cols["USUBJID"].get("role") == "subject_id"
    assert cols["FEV1_CAT"].get("levels") == ["low", "mid", "high"]
