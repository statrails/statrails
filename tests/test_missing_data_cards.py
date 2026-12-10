"""The three cards that opt in to na_action multiple_imputation (TK5 M2):
continuous.ancova_adjusted_mean_difference, continuous.mean_difference and
categorical.logistic_or_adjusted, run on the real cards through run_request.

Reference values that need R's distribution functions are computed by `code`
cases in the same R process from the request outputs (`out[[name]]`).
"""

import json

import pytest

from statrails.paths import RUNTIME_R_DIR, TOOLKITS_DIR, load_cards

from conftest import run_r

DRIVER = r"""
args <- commandArgs(trailingOnly = TRUE)
STATRAILS_RUNTIME_DIR <- args[1]
source(file.path(STATRAILS_RUNTIME_DIR, "run_tool.R"))
cards_dir <- args[2]
cases <- jsonlite::fromJSON(args[3], simplifyVector = FALSE)
out <- list()
for (case in cases) {
  res <- tryCatch({
    if (case$kind == "request") {
      data <- eval(parse(text = case$data), envir = globalenv())
      r <- run_request(case$req, data, cards_dir)
      r$loaded_namespaces <- NULL
      r
    } else {
      eval(parse(text = case$code), envir = globalenv())
    }
  }, error = function(e) list(r_error = conditionMessage(e)))
  out[[case$name]] <- res
}
cat(to_json(out))
"""

NHANES = "mice::nhanes2"
LUNG = "local({ l <- survival::lung; l$sex <- factor(l$sex, 1:2, c('Male', 'Female')); l })"
BIRTH = """local({
  b <- MASS::birthwt
  b$low2 <- factor(ifelse(seq_along(b$low) %% 11 == 0, NA, b$low), 0:1, c('no', 'yes'))
  b$smoker <- factor(b$smoke, 0:1, c('no', 'yes'))
  b$lwt2 <- ifelse(seq_along(b$lwt) %% 9 == 0, NA, b$lwt)
  b
})"""
TINY = "data.frame(y = c(1, 2, NA, 4, 5, 6), g = factor(c('a', 'a', 'a', 'a', 'a', 'b')))"

ANCOVA = "continuous.ancova_adjusted_mean_difference"
MEANDIFF = "continuous.mean_difference"
LOGIT = "categorical.logistic_or_adjusted"
A_ROLES = {"outcome": "chl", "group": "age", "covariate": ["bmi"]}
L_ROLES = {"outcome": "low2", "exposure": "smoker", "covariate": ["lwt2", "age"]}
M_ROLES = {"outcome": "wt.loss", "group": "sex"}
MI5 = {"m": 5}


def req(tool, roles, args=None, na_action="multiple_imputation", na_options=MI5):
    r = {"tool_id": tool, "roles": roles, "args": args or {}, "na_action": na_action}
    if na_options is not None:
        r["na_options"] = na_options
    return r


def contrast_ci_code(name):
    """ucl - estimate and estimate - lcl, and qt(1 - (1 - 0.95) / (2k), df) * se, per contrast row."""
    return (f"o <- out[['{name}']]$outputs; c <- o[o$type == 'contrast', ]; k <- nrow(c); "
            "list(half_hi = c$ucl - c$estimate, half_lo = c$estimate - c$lcl, "
            "want = stats::qt(1 - (1 - 0.95) / (2 * k), c$df) * c$se)")


CASES = [
    {"name": "ancova_refuse", "kind": "request", "data": NHANES, "req": req(ANCOVA, A_ROLES, na_action="refuse", na_options=None)},
    {"name": "ancova_none", "kind": "request", "data": NHANES, "req": req(ANCOVA, A_ROLES)},
    {"name": "ancova_holm", "kind": "request", "data": NHANES, "req": req(ANCOVA, A_ROLES, {"adjust": "holm"})},
    {"name": "ancova_bonferroni", "kind": "request", "data": NHANES, "req": req(ANCOVA, A_ROLES, {"adjust": "bonferroni"})},
    {"name": "ancova_dunnettx", "kind": "request", "data": NHANES, "req": req(ANCOVA, A_ROLES, {"adjust": "dunnettx"})},
    {"name": "holm_ci", "kind": "code", "code": contrast_ci_code("ancova_holm")},
    {"name": "bonferroni_ci", "kind": "code", "code": contrast_ci_code("ancova_bonferroni")},
    {"name": "md_greater", "kind": "request", "data": LUNG, "req": req(MEANDIFF, M_ROLES, {"alternative": "greater"})},
    {"name": "md_greater_ref", "kind": "code",
     "code": "o <- out[['md_greater']]$outputs; list(p = stats::pt(o$t, o$df, lower.tail = FALSE), "
             "lcl = o$estimate - stats::qt(0.95, o$df) * o$se)"},
    {"name": "md_less", "kind": "request", "data": LUNG, "req": req(MEANDIFF, M_ROLES, {"alternative": "less"})},
    {"name": "md_less_ref", "kind": "code",
     "code": "o <- out[['md_less']]$outputs; list(p = stats::pt(o$t, o$df), "
             "ucl = o$estimate + stats::qt(0.95, o$df) * o$se)"},
    {"name": "md_student", "kind": "request", "data": LUNG, "req": req(MEANDIFF, M_ROLES, {"var_equal": True})},
    {"name": "logit_wald", "kind": "request", "data": BIRTH, "req": req(LOGIT, L_ROLES, {"ci": "wald"})},
    {"name": "logit_wald_ref", "kind": "code",
     "code": "o <- out[['logit_wald']]$outputs; list(or = exp(o$coef))"},
    {"name": "logit_profile", "kind": "request", "data": BIRTH, "req": req(LOGIT, L_ROLES, {"ci": "profile"})},
    {"name": "logit_default", "kind": "request", "data": BIRTH, "req": req(LOGIT, L_ROLES)},
    {"name": "logit_firth", "kind": "request", "data": BIRTH, "req": req(LOGIT, L_ROLES, {"ci": "wald", "firth": True})},
    {"name": "tiny_refused", "kind": "request", "data": TINY, "req": req(MEANDIFF, {"outcome": "y", "group": "g"})},
]


@pytest.fixture(scope="module")
def r_results(tmp_path_factory) -> dict:
    tmp = tmp_path_factory.mktemp("mi_cards")
    script = tmp / "cards.R"
    script.write_text(DRIVER, encoding="utf-8")
    proc = run_r(script, [str(RUNTIME_R_DIR), str(TOOLKITS_DIR), json.dumps(CASES)], home=tmp, timeout=900)
    assert proc.returncode == 0, proc.stderr[-3000:]
    return json.loads(proc.stdout)


def first(x):
    """A length-1 R vector comes back unboxed."""
    return x[0] if isinstance(x, list) else x


def contrasts(resp):
    return [r for r in resp["outputs"] if r["type"] == "contrast"]


def holm(ps):
    order = sorted(range(len(ps)), key=lambda i: ps[i])
    out, running = [0.0] * len(ps), 0.0
    for rank, i in enumerate(order):
        running = max(running, min(1.0, (len(ps) - rank) * ps[i]))
        out[i] = running
    return out


# ------------------------------------------------------------------ cards


def test_three_cards_opt_in_on_outcome_and_covariate_only():
    cards = load_cards(TOOLKITS_DIR)
    for tool in (ANCOVA, MEANDIFF, LOGIT):
        policy = cards[tool]["na_policy"]
        mi = sorted(r for r, actions in policy.items() if "multiple_imputation" in actions)
        assert mi == sorted(r for r in ("outcome", "covariate") if r in policy), tool
        assert cards[tool]["multiple_imputation"]
    others = [t for t, c in cards.items() if t not in (ANCOVA, MEANDIFF, LOGIT)
              and any("multiple_imputation" in (a or []) for a in (c.get("na_policy") or {}).values())]
    assert others == []


def test_ancova_needs_decision_lists_multiple_imputation(r_results):
    resp = r_results["ancova_refuse"]
    assert resp["status"] == "needs_decision"
    assert "multiple_imputation" in resp["allowed_na_actions"]


# ------------------------------------------------------------------ ANCOVA


def test_ancova_mi_pools_lsmeans_and_contrasts(r_results):
    resp = r_results["ancova_none"]
    assert resp["status"] == "ok", resp
    types = [r["type"] for r in resp["outputs"]]
    assert types == ["lsmean"] * 3 + ["contrast"] * 2
    assert all(r["t"] is None and r["p_value"] is None for r in resp["outputs"] if r["type"] == "lsmean")
    assert resp["implementation"]["calls"] == ["stats::lm", "emmeans::emmeans", "emmeans::contrast",
                                               "mice::mice", "mice::pool.scalar"]
    assert resp["mi"]["n_imputed"] == {"chl": 10, "bmi": 9}
    assert {c["check"]: c["status"] for c in resp["checks"]}["n_levels"] == "passed"


@pytest.mark.parametrize("adjust", ["holm", "bonferroni"])
def test_ancova_adjusted_p_values_are_p_adjust_of_the_unadjusted(r_results, adjust):
    none = [r["p_value"] for r in contrasts(r_results["ancova_none"])]
    got = [r["p_value"] for r in contrasts(r_results[f"ancova_{adjust}"])]
    want = holm(none) if adjust == "holm" else [min(1.0, 2 * p) for p in none]
    for g, w in zip(got, want):
        assert abs(g - w) <= 1e-12


@pytest.mark.parametrize("adjust", ["holm", "bonferroni"])
def test_ancova_adjusted_contrast_ci_uses_the_bonferroni_level(r_results, adjust):
    ci = r_results[f"{adjust}_ci"]
    for hi, lo, want in zip(ci["half_hi"], ci["half_lo"], ci["want"]):
        assert abs(hi - want) <= 1e-10 * max(1, want) and abs(lo - want) <= 1e-10 * max(1, want)


def test_ancova_adjustment_leaves_estimates_alone(r_results):
    for a, b in zip(r_results["ancova_none"]["outputs"], r_results["ancova_holm"]["outputs"]):
        assert a["estimate"] == b["estimate"] and a["se"] == b["se"]


def test_ancova_dunnettx_is_refused(r_results):
    resp = r_results["ancova_dunnettx"]
    assert resp["status"] == "refused" and resp["reason"] == "mi_not_supported"


# --------------------------------------------------------- mean difference


def test_mean_difference_greater_one_sided_p_and_lower_bound(r_results):
    row = r_results["md_greater"]["outputs"][0]
    ref = r_results["md_greater_ref"]
    assert abs(row["p_value"] - first(ref["p"])) <= 1e-12
    assert abs(row["lcl"] - first(ref["lcl"])) <= 1e-10


def test_mean_difference_greater_has_no_finite_upper_bound(r_results):
    row = r_results["md_greater"]["outputs"][0]
    assert row.get("ucl") in (None, "Inf")


def test_mean_difference_less_one_sided(r_results):
    row = r_results["md_less"]["outputs"][0]
    ref = r_results["md_less_ref"]
    assert abs(row["p_value"] - first(ref["p"])) <= 1e-12
    assert abs(row["ucl"] - first(ref["ucl"])) <= 1e-10
    assert row.get("lcl") in (None, "-Inf")


def test_mean_difference_student_uses_its_own_df(r_results):
    welch = r_results["md_greater"]["outputs"][0]
    student = r_results["md_student"]["outputs"][0]
    assert student["method"] != welch["method"] and student["df"] != welch["df"]


# ---------------------------------------------------------------- logistic


def test_logistic_wald_pools_on_the_log_scale_and_exponentiates(r_results):
    resp = r_results["logit_wald"]
    assert resp["status"] == "ok", resp
    for row, or_ in zip(resp["outputs"], r_results["logit_wald_ref"]["or"]):
        assert abs(row["or"] - or_) <= 1e-12 * max(1, or_)
        assert row["lcl"] < row["or"] < row["ucl"]
        assert row["events"] is None  # varies across imputations: NA


@pytest.mark.parametrize("name", ["logit_profile", "logit_default", "logit_firth"])
def test_logistic_profile_or_firth_is_refused(r_results, name):
    resp = r_results[name]
    assert resp["status"] == "refused" and resp["reason"] == "mi_not_supported", resp
    assert 'ci == "wald"' in resp["message"]


# ------------------------------------------------------------ preconditions


def test_precondition_refusal_names_the_imputation(r_results):
    resp = r_results["tiny_refused"]
    assert resp["status"] == "refused" and resp["reason"] == "precondition_failed"
    assert resp["message"].startswith("In imputation 1 of 5:") and resp["imputation"] == 1
