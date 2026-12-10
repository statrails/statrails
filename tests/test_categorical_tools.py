"""Categorical toolkit M2-M5 tools: behaviour the golden tests cannot express.

The golden tests (runtime/R/tests/run_golden.R) carry the published,
textbook and cross-package values; test_export_scripts.py checks that each
exported script reproduces them. This file covers traced calls, warnings,
refusals and card structure. R cases run in one R process against the
shipped cards.
"""

import json

import pytest

from statrails.paths import RUNTIME_R_DIR, TOOLKITS_DIR, load_cards
from statrails.server.validation import ValidationError, validate_run

from conftest import run_r

M2 = ["proportion_ci", "risk_difference", "risk_ratio", "odds_ratio", "association_test", "trend_test",
      "paired_proportions", "logistic_or_adjusted", "marginal_risk_difference", "marginal_risk_ratio",
      "rate_ci", "poisson_rate_ratio_unadjusted", "poisson_rate_ratio_adjusted", "negbin_rate_ratio_unadjusted",
      "negbin_rate_ratio_adjusted", "proportional_odds_or_unadjusted", "proportional_odds_or_adjusted"]
ORDINAL = [t for t in M2 if t.startswith("proportional_odds")]
COUNT = [t for t in M2 if "rate" in t and "risk" not in t]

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

NEWCOMBE_A = ("data.frame(arm = factor(rep(c('control', 'exposed'), c(80, 70)), c('control', 'exposed')), "
              "resp = c(rep(1, 48), rep(0, 32), rep(1, 56), rep(0, 14)))")
TWO_STRATA = ("data.frame(site = rep(c('s1', 's2'), c(40, 60)), arm = factor(c(rep(c('control', 'exposed'), each = 20), "
              "rep(c('control', 'exposed'), each = 30)), c('control', 'exposed')), resp = c(rep(1:0, c(2, 18)), "
              "rep(1:0, c(5, 15)), rep(1:0, c(4, 26)), rep(1:0, c(10, 20))))")
TEA = ("data.frame(truth = factor(rep(c('milk', 'milk', 'tea', 'tea'), c(3, 1, 1, 3))), "
       "guess = factor(rep(c('milk', 'tea', 'milk', 'tea'), c(3, 1, 1, 3))))")
APPROVAL = ("local({k <- c(794, 150, 86, 570); first <- rep(c('approve', 'approve', 'disapprove', 'disapprove'), k); "
            "second <- rep(c('approve', 'disapprove', 'approve', 'disapprove'), k); "
            "data.frame(id = rep(seq_len(1600), 2), survey = factor(rep(c('first', 'second'), each = 1600), "
            "c('first', 'second')), approval = factor(c(first, second), c('disapprove', 'approve')))})")
ZERO_EVENTS = ("data.frame(arm = factor(rep(c('control', 'exposed'), c(29, 56)), c('control', 'exposed')), "
               "resp = c(rep(0, 29), rep(1, 5), rep(0, 51)))")
ALCOHOL = ("local({lv <- c('0', '<1', '1-2', '3-5', '>=6'); present <- c(48, 38, 5, 1, 1); "
           "absent <- c(17066, 14464, 788, 126, 37); data.frame(alcohol = factor(rep(rep(lv, 2), c(present, absent)), lv), "
           "malformation = rep(c(1, 0), c(sum(present), sum(absent))))})")


def req(tool, roles, args=None, na_action="refuse"):
    return {"tool_id": f"categorical.{tool}", "roles": roles, "args": args or {}, "na_action": na_action}


BIRTHWT = ("local({d <- MASS::birthwt; d$race <- factor(d$race, 1:3, c('white', 'black', 'other')); "
           "d$smoke <- factor(d$smoke, 0:1, c('nonsmoker', 'smoker')); d})")
# Separation: no events at all in level 'b' of x.
SEPARATED = ("data.frame(y = c(rep(0:1, 20), rep(0, 20)), x = factor(rep(c('a', 'b'), c(40, 20))), "
             "z = c(seq_len(40) %% 7, seq_len(20) %% 5))")
ADJ = {"outcome": "low", "exposure": "smoke", "covariate": ["age", "lwt", "race"]}

WINE = "ordinal::wine"
# Non-proportional odds: group A sits in the middle category, group B at both ends.
NONPO = ("data.frame(y = factor(c(rep('mid', 100), rep(c('low', 'high'), 50)), c('low', 'mid', 'high')), "
         "g = factor(rep(c('A', 'B'), each = 100)))")
QUINE = "MASS::quine"
INSURANCE = "MASS::Insurance"
INS_ADJ = {"outcome": "Claims", "exposure": "District", "covariate": ["Group", "Age"], "person_time": "Holders"}

RD = {"outcome": "resp", "group": "arm"}
CASES = [
    {"name": "po_no_cov", "data": WINE,
     "req": req("proportional_odds_or_adjusted", {"outcome": "rating", "exposure": "temp"})},
    {"name": "po_wine", "data": WINE,
     "req": req("proportional_odds_or_adjusted", {"outcome": "rating", "exposure": "temp", "covariate": "contact"})},
    {"name": "po_ref", "data": WINE,
     "req": req("proportional_odds_or_adjusted", {"outcome": "rating", "exposure": "temp", "covariate": "contact"},
                {"reference": "warm"})},
    {"name": "po_nonpo", "data": NONPO, "req": req("proportional_odds_or_unadjusted", {"outcome": "y", "exposure": "g"})},
    {"name": "pois_quine", "data": QUINE, "req": req("poisson_rate_ratio_unadjusted", {"outcome": "Days", "exposure": "Eth"})},
    {"name": "nb_quine", "data": QUINE, "req": req("negbin_rate_ratio_unadjusted", {"outcome": "Days", "exposure": "Eth"})},
    {"name": "pois_ins", "data": INSURANCE, "req": req("poisson_rate_ratio_adjusted", INS_ADJ)},
    {"name": "pois_ins_robust", "data": INSURANCE, "req": req("poisson_rate_ratio_adjusted", INS_ADJ, {"robust_se": True})},
    {"name": "rate_per100", "data": INSURANCE,
     "req": req("rate_ci", {"outcome": "Claims", "person_time": "Holders"}, {"per": 100})},
    {"name": "rate_per1", "data": INSURANCE, "req": req("rate_ci", {"outcome": "Claims", "person_time": "Holders"})},
    {"name": "rate_zero_pt", "data": "data.frame(n = c(1, 2, 3), pt = c(1, 0, 2))",
     "req": req("rate_ci", {"outcome": "n", "person_time": "pt"})},
    {"name": "logit_no_covariate", "data": BIRTHWT,
     "req": req("logistic_or_adjusted", {"outcome": "low", "exposure": "smoke"})},
    {"name": "logit_ml", "data": BIRTHWT, "req": req("logistic_or_adjusted", ADJ)},
    {"name": "logit_firth", "data": BIRTHWT, "req": req("logistic_or_adjusted", ADJ, {"firth": True})},
    {"name": "logit_separated", "data": SEPARATED,
     "req": req("logistic_or_adjusted", {"outcome": "y", "exposure": "x", "covariate": "z"})},
    {"name": "logit_separated_firth", "data": SEPARATED,
     "req": req("logistic_or_adjusted", {"outcome": "y", "exposure": "x", "covariate": "z"}, {"firth": True})},
    {"name": "mrd", "data": BIRTHWT, "req": req("marginal_risk_difference", ADJ)},
    {"name": "mrd_ref", "data": BIRTHWT, "req": req("marginal_risk_difference", ADJ, {"reference": "smoker"})},
    {"name": "mrr", "data": BIRTHWT, "req": req("marginal_risk_ratio", ADJ)},
    {"name": "mrd_race", "data": BIRTHWT,
     "req": req("marginal_risk_difference", {"outcome": "low", "exposure": "race", "covariate": ["age", "smoke"]})},
    {"name": "rd_default", "data": NEWCOMBE_A, "req": req("risk_difference", RD)},
    {"name": "rd_strat", "data": TWO_STRATA, "req": req("risk_difference", {**RD, "strata": "site"})},
    {"name": "rd_wald", "data": NEWCOMBE_A, "req": req("risk_difference", RD, {"method": "wald"})},
    {"name": "rd_wald_flipped", "data": NEWCOMBE_A, "req": req("risk_difference", RD, {"method": "wald", "outcome_level": "0"})},
    {"name": "rd_wald_reference", "data": NEWCOMBE_A, "req": req("risk_difference", RD, {"method": "wald", "reference": "exposed"})},
    {"name": "rd_newcombe_strat", "data": TWO_STRATA,
     "req": req("risk_difference", {**RD, "strata": "site"}, {"method": "newcombe"})},
    {"name": "rr_strat_mn", "data": TWO_STRATA, "req": req("risk_ratio", {**RD, "strata": "site"}, {"method": "mn"})},
    {"name": "or_zero", "data": ZERO_EVENTS, "req": req("odds_ratio", RD)},
    {"name": "or_wald", "data": NEWCOMBE_A, "req": req("odds_ratio", RD)},
    {"name": "assoc_auto_tea", "data": TEA, "req": req("association_test", {"outcome": "guess", "group": "truth"})},
    {"name": "assoc_chisq_tea", "data": TEA,
     "req": req("association_test", {"outcome": "guess", "group": "truth"}, {"test": "chisq"})},
    {"name": "trend_bad_scores", "data": ALCOHOL,
     "req": req("trend_test", {"outcome": "malformation", "group": "alcohol"}, {"scores": [1, 2]})},
    {"name": "trend_two_levels", "data": NEWCOMBE_A, "req": req("trend_test", {"outcome": "resp", "group": "arm"})},
    {"name": "paired_ok", "data": APPROVAL,
     "req": req("paired_proportions", {"subject_id": "id", "visit": "survey", "outcome": "approval"})},
    {"name": "paired_incomplete", "data": f"{APPROVAL}[-1, ]",
     "req": req("paired_proportions", {"subject_id": "id", "visit": "survey", "outcome": "approval"})},
    {"name": "paired_incomplete_cc", "data": f"{APPROVAL}[-1, ]",
     "req": req("paired_proportions", {"subject_id": "id", "visit": "survey", "outcome": "approval"},
                na_action="complete_case")},
]


@pytest.fixture(scope="module")
def r_results(tmp_path_factory) -> dict:
    home = tmp_path_factory.mktemp("cattools")
    script = home / "driver.R"
    script.write_text(DRIVER, encoding="utf-8")
    proc = run_r(script, [str(RUNTIME_R_DIR), str(TOOLKITS_DIR), json.dumps(CASES)], home=home, timeout=600)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


def ok(resp: dict) -> dict:
    assert resp.get("status") == "ok", resp
    return resp["outputs"][0]


def check(resp: dict, name: str) -> dict:
    found = [c for c in resp.get("checks") or [] if c["check"] == name]
    assert len(found) == 1, resp
    return found[0]


# ------------------------------------------------------------------ cards

@pytest.fixture(scope="module")
def cards() -> dict:
    return {k: v for k, v in load_cards(TOOLKITS_DIR).items() if k.startswith("categorical.")}


def test_m2_cards_ship(cards):
    assert {f"categorical.{t}" for t in M2} <= set(cards)


@pytest.mark.parametrize("tool", M2)
def test_card_types_its_outcome_and_has_an_independent_golden(cards, tool):
    card = cards[f"categorical.{tool}"]
    assert card["data_roles"]["types"]["outcome"] in ("binary", "factor", "count", "ordinal")
    sources = {t.get("source") for t in card["golden_tests"]}
    assert sources & {"published", "textbook", "cross_package", "sas"}, sources


@pytest.mark.parametrize("tool", [t for t in M2 if t != "association_test" and t not in COUNT + ORDINAL])
def test_binary_cards_take_outcome_level(cards, tool):
    card = cards[f"categorical.{tool}"]
    assert card["data_roles"]["types"]["outcome"] == "binary"
    assert "outcome_level" in {a["name"] for a in card["arguments"]}


def test_paired_card_structure(cards):
    card = cards["categorical.paired_proportions"]
    assert card["data_roles"]["paired"] is True
    assert set(card["data_roles"]["required"]) == {"subject_id", "visit", "outcome"}
    assert not card["data_roles"].get("optional")
    assert "levels" in {a["name"] for a in card["arguments"]}


# ------------------------------------------------------- risk difference

def test_risk_difference_default_is_scas_and_traces_scoreci(r_results):
    resp = r_results["rd_default"]
    assert ok(resp)["method"] == "scas"
    assert resp["implementation"]["calls"] == ["ratesci::scoreci"]
    assert set(resp["implementation"]["not_applicable"]) == {"ratesci::moverci", "stats::prop.test"}


def test_stratified_score_interval_is_traced(r_results):
    resp = r_results["rd_strat"]
    out = ok(resp)
    assert out["n_strata"] == 2 and out["method"] == "scas"
    assert resp["implementation"] == {"calls": ["ratesci::scoreci"], "verified": True,
                                      "not_applicable": ["ratesci::moverci", "stats::prop.test"]}


def test_wald_traces_prop_test(r_results):
    assert r_results["rd_wald"]["implementation"]["calls"] == ["stats::prop.test"]


def test_outcome_level_flip_negates_the_difference(r_results):
    a, b = ok(r_results["rd_wald"]), ok(r_results["rd_wald_flipped"])
    assert b["p_comparison"] == pytest.approx(1 - a["p_comparison"])
    assert b["estimate"] == pytest.approx(-a["estimate"])
    assert (b["lcl"], b["ucl"]) == pytest.approx((-a["ucl"], -a["lcl"]))


def test_reference_swaps_the_groups(r_results):
    a, b = ok(r_results["rd_wald"]), ok(r_results["rd_wald_reference"])
    assert (b["comparison"], b["reference"]) == ("control", "exposed")
    assert b["estimate"] == pytest.approx(-a["estimate"])


def test_unstratifiable_method_with_strata_is_refused(r_results):
    resp = r_results["rd_newcombe_strat"]
    assert resp["status"] == "error" and resp["reason"] == "invalid_arguments", resp
    assert "scas" in resp["message"] and "mn" in resp["message"]


def test_risk_ratio_stratified_mn(r_results):
    resp = r_results["rr_strat_mn"]
    out = ok(resp)
    assert out["method"] == "mn" and out["n_strata"] == 2 and out["lcl"] < out["estimate"] < out["ucl"]
    assert resp["implementation"]["calls"] == ["ratesci::scoreci"]


# ------------------------------------------------------------ odds ratio

def test_zero_events_refused_with_redirect(r_results):
    resp = r_results["or_zero"]
    assert resp["status"] == "refused" and resp["reason"] == "precondition_failed", resp
    c = check(resp, "outcome_both_levels")
    assert c["status"] == "failed" and c["redirect"] == "categorical.risk_difference"


def test_odds_ratio_wald_traces_desctools_and_reports_no_breslow_day(r_results):
    resp = r_results["or_wald"]
    out = ok(resp)
    assert resp["implementation"]["calls"] == ["DescTools::OddsRatio"]
    assert out["breslow_day_p"] is None
    assert out["estimate"] == pytest.approx((56 / 14) / (48 / 32))


# ------------------------------------------------------ association test

def test_auto_picks_fisher_for_sparse_table(r_results):
    resp = r_results["assoc_auto_tea"]
    assert ok(resp)["test"] == "fisher"
    assert resp["implementation"]["calls"] == ["stats::fisher.test"]
    assert check(resp, "expected_counts")["status"] == "skipped"


def test_forced_chisq_on_sparse_table_warns_and_names_fisher(r_results):
    resp = r_results["assoc_chisq_tea"]
    assert ok(resp)["test"] == "chisq"
    assert resp["implementation"]["calls"] == ["stats::chisq.test"]
    assert check(resp, "expected_counts")["status"] == "failed"
    assert any("Fisher" in w for w in resp["warnings"])


# ------------------------------------------------------------ trend test

def test_trend_scores_must_match_levels(r_results):
    resp = r_results["trend_bad_scores"]
    assert resp["status"] == "error" and resp["reason"] == "invalid_arguments", resp
    assert "one value per level" in resp["message"]


def test_trend_with_two_levels_is_refused(r_results):
    resp = r_results["trend_two_levels"]
    assert resp["status"] in ("refused", "error"), resp
    assert resp["status"] != "ok"


# ---------------------------------------------------------------- paired

def test_paired_difference_is_second_minus_first(r_results):
    resp = r_results["paired_ok"]
    out = ok(resp)
    assert (out["first"], out["second"]) == ("first", "second")
    assert out["p_second"] - out["p_first"] == pytest.approx(-0.04)
    assert out["lcl"] < out["estimate"] < out["ucl"] < 0
    assert resp["n_used"] == 1600
    assert resp["implementation"]["calls"] == ["ratesci::scorepairci", "stats::mcnemar.test"]


def test_incomplete_pairs_need_a_decision(r_results):
    resp = r_results["paired_incomplete"]
    assert resp["status"] == "needs_decision" and resp["reason"] == "incomplete_pairs", resp
    assert resp["incomplete_pairs"]["n_subjects"] == 1


def test_incomplete_pairs_complete_case_drops_the_subject(r_results):
    resp = r_results["paired_incomplete_cc"]
    assert ok(resp)["n_pairs"] == 1599
    assert resp["n_dropped"] == 1


# ---------------------------------------------------------- binary models

def test_adjusted_logistic_requires_a_covariate(r_results):
    resp = r_results["logit_no_covariate"]
    assert resp["status"] == "error" and resp["reason"] == "invalid_roles", resp


def test_logistic_ml_traces_glm_not_logistf(r_results):
    resp = r_results["logit_ml"]
    rows = resp["outputs"]
    assert resp["status"] == "ok", resp
    assert resp["implementation"]["calls"] == ["stats::glm"]
    assert resp["implementation"]["not_applicable"] == ["logistf::logistf"]
    exp_rows = [r for r in rows if r["is_exposure"]]
    assert [r["term"] for r in exp_rows] == ["smokesmoker"] and all(r["method"] == "ml" for r in rows)
    assert "(Intercept)" not in {r["term"] for r in rows}


def test_logistic_firth_traces_logistf(r_results):
    resp = r_results["logit_firth"]
    assert resp["status"] == "ok", resp
    assert resp["implementation"]["calls"] == ["logistf::logistf"]
    ml = {r["term"]: r["coef"] for r in r_results["logit_ml"]["outputs"]}
    firth = {r["term"]: r["coef"] for r in resp["outputs"]}
    # Firth shrinks toward 0, slightly, with 189 rows.
    assert abs(firth["smokesmoker"]) < abs(ml["smokesmoker"]) and firth["smokesmoker"] == pytest.approx(ml["smokesmoker"], rel=0.1)


def test_separation_refused_under_ml_but_fitted_by_firth(r_results):
    resp = r_results["logit_separated"]
    assert resp["status"] == "refused" and resp["reason"] == "precondition_failed", resp
    assert check(resp, "outcome_both_levels")["status"] == "failed" and "firth" in resp["message"]
    ok_resp = r_results["logit_separated_firth"]
    assert ok_resp["status"] == "ok", ok_resp
    assert check(ok_resp, "outcome_both_levels")["status"] == "skipped"
    xb = next(r for r in ok_resp["outputs"] if r["term"] == "xb")
    assert xb["or"] < 0.1 and xb["lcl"] > 0


def test_marginal_difference_traces_glm_and_avg_comparisons(r_results):
    resp = r_results["mrd"]
    out = ok(resp)
    assert resp["implementation"]["calls"] == ["stats::glm", "marginaleffects::avg_comparisons"]
    assert out["estimate"] == pytest.approx(out["risk_comparison"] - out["risk_reference"], abs=1e-9)
    assert (out["comparison"], out["reference"], out["scale"]) == ("smoker", "nonsmoker", "difference")


def test_marginal_reference_flips_the_sign(r_results):
    a, b = ok(r_results["mrd"]), ok(r_results["mrd_ref"])
    assert (b["comparison"], b["reference"]) == ("nonsmoker", "smoker")
    assert b["estimate"] == pytest.approx(-a["estimate"], abs=1e-9)
    assert b["se"] == pytest.approx(a["se"], rel=1e-6)


def test_marginal_ratio_matches_the_difference_risks(r_results):
    d, r = ok(r_results["mrd"]), ok(r_results["mrr"])
    assert r["estimate"] == pytest.approx(d["risk_comparison"] / d["risk_reference"], rel=1e-9)
    assert r["scale"] == "log" and r["lcl"] < r["estimate"] < r["ucl"]


def test_marginal_multilevel_exposure_gives_one_row_per_level(r_results):
    resp = r_results["mrd_race"]
    assert resp["status"] == "ok", resp
    assert [(o["comparison"], o["reference"]) for o in resp["outputs"]] == [("black", "white"), ("other", "white")]


# ------------------------------------------------------------ count tools

def test_card_count_outcomes(cards):
    for t in COUNT:
        assert cards[f"categorical.{t}"]["data_roles"]["types"]["outcome"] == "count"


def test_poisson_on_quine_is_overdispersed_and_redirects_to_negbin(r_results):
    resp = r_results["pois_quine"]
    assert resp["status"] == "ok", resp
    c = check(resp, "overdispersion")
    assert c["status"] == "failed" and c["redirect"] == "categorical.negbin_rate_ratio_unadjusted"
    assert ok(resp)["dispersion"] > 10


def test_negbin_has_same_estimate_wider_interval(r_results):
    p, nb = ok(r_results["pois_quine"]), ok(r_results["nb_quine"])
    assert r_results["nb_quine"]["implementation"]["calls"] == ["MASS::glm.nb"]
    assert nb["rate_ratio"] == pytest.approx(p["rate_ratio"], rel=1e-4)
    assert nb["se"] > 3 * p["se"] and nb["theta"] > 0 and nb["family"] == "negbin"


def test_robust_se_traces_sandwich_and_uses_wald(r_results):
    plain, robust = r_results["pois_ins"], r_results["pois_ins_robust"]
    assert plain["implementation"]["calls"] == ["stats::glm"]
    assert plain["implementation"]["not_applicable"] == ["sandwich::vcovHC"]
    assert robust["implementation"]["calls"] == ["stats::glm", "sandwich::vcovHC"]
    r = next(o for o in robust["outputs"] if o["term"] == "District4")
    assert (r["vcov"], r["ci"]) == ("HC3", "wald")
    assert check(robust, "overdispersion")["status"] == "skipped"
    p = next(o for o in plain["outputs"] if o["term"] == "District4")
    assert r["coef"] == pytest.approx(p["coef"]) and r["se"] != pytest.approx(p["se"])


def test_rate_ci_per_multiplier_scales(r_results):
    a, b = ok(r_results["rate_per1"]), ok(r_results["rate_per100"])
    assert (b["rate"], b["lcl"], b["ucl"]) == pytest.approx((100 * a["rate"], 100 * a["lcl"], 100 * a["ucl"]))
    assert a["rate"] == pytest.approx(3151 / 23359)


def test_rate_ci_refuses_zero_person_time(r_results):
    resp = r_results["rate_zero_pt"]
    assert resp["status"] == "refused" and check(resp, "positive")["status"] == "failed", resp


COUNT_META = {"id": "counts", "columns": [
    {"name": "n", "type": "numeric", "integer_valued": True, "min": 0, "max": 12},
    {"name": "arm", "type": "factor", "n_levels": 2, "levels": ["A", "B"]},
    {"name": "site", "type": "factor", "n_levels": 3, "levels": ["s1", "s2", "s3"]},
    {"name": "pt", "type": "numeric", "integer_valued": False, "min": 0.1, "max": 3},
]}


def test_unadjusted_rate_ratio_rejects_strata_on_the_server(cards):
    card = cards["categorical.poisson_rate_ratio_unadjusted"]
    with pytest.raises(ValidationError) as e:
        validate_run(card, COUNT_META, {"outcome": "n", "exposure": "arm", "strata": "site"}, None, "refuse")
    assert e.value.reason == "invalid_roles"
    assert validate_run(card, COUNT_META, {"outcome": "n", "exposure": "arm", "person_time": "pt"}, None, "refuse")


# ---------------------------------------------------------------- ordinal

def test_card_ordinal_outcomes(cards):
    for t in ORDINAL:
        assert cards[f"categorical.{t}"]["data_roles"]["types"]["outcome"] == "ordinal"


def test_adjusted_proportional_odds_requires_a_covariate(r_results):
    resp = r_results["po_no_cov"]
    assert resp["status"] == "error" and resp["reason"] == "invalid_roles", resp


def test_proportional_odds_rows_and_trace(r_results):
    resp = r_results["po_wine"]
    assert resp["status"] == "ok", resp
    assert resp["implementation"]["calls"] == ["ordinal::clm"]
    rows = {r["term"]: r for r in resp["outputs"]}
    assert [r["kind"] for r in resp["outputs"]] == ["threshold"] * 4 + ["exposure", "covariate"]
    t = rows["tempwarm"]
    assert t["or"] > 1 and t["lcl"] < t["or"] < t["ucl"] and t["po_p"] > 0.05
    assert rows["1|2"]["or"] is None and rows["1|2"]["n_levels"] == 5
    assert not any("Proportional odds" in w for w in resp["warnings"])


def test_reference_inverts_the_cumulative_or(r_results):
    a = next(r for r in r_results["po_wine"]["outputs"] if r["is_exposure"])
    b = next(r for r in r_results["po_ref"]["outputs"] if r["is_exposure"])
    assert b["term"] == "tempcold" and b["coef"] == pytest.approx(-a["coef"], rel=1e-5)


def test_non_proportional_odds_warns(r_results):
    resp = r_results["po_nonpo"]
    assert resp["status"] == "ok", resp
    gB = next(r for r in resp["outputs"] if r["term"] == "gB")
    assert gB["po_p"] < 0.001
    assert any("Proportional odds may not hold for g" in w for w in resp["warnings"]), resp["warnings"]


def test_ordinal_outcome_rejects_two_levels_on_the_server(cards):
    meta = {"id": "o", "columns": [
        {"name": "y2", "type": "factor", "n_levels": 2, "levels": ["no", "yes"]},
        {"name": "y3", "type": "factor", "n_levels": 3, "levels": ["low", "mid", "high"]},
        {"name": "arm", "type": "factor", "n_levels": 2, "levels": ["A", "B"]}]}
    card = cards["categorical.proportional_odds_or_unadjusted"]
    with pytest.raises(ValidationError) as e:
        validate_run(card, meta, {"outcome": "y2", "exposure": "arm"}, None, "refuse")
    assert e.value.reason == "invalid_roles"
    assert validate_run(card, meta, {"outcome": "y3", "exposure": "arm"}, None, "refuse")
