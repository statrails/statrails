"""TK5 M3: missing_data.missingness_summary and missing_data.mcar_test.

References are computed independently in base R (`code` cases) in the same
R process as the requests (`out[[name]]` holds earlier results).
"""

import json

import pytest

from statrails.paths import RUNTIME_R_DIR, TOOLKITS_DIR, load_cards

from conftest import run_r
from test_missing_data_cards import DRIVER

SUMMARY = "missing_data.missingness_summary"
MCAR = "missing_data.mcar_test"
FEV = "mmrm::fev_data"
# fev_data without 5 subject x visit rows (PT1 VIS1, PT2 VIS4, PT3 VIS2 and VIS3, PT5 VIS1).
FEV_HOLES = """local({
  d <- mmrm::fev_data
  drop <- (d$USUBJID == 'PT1' & d$AVISIT == 'VIS1') | (d$USUBJID == 'PT2' & d$AVISIT == 'VIS4') |
          (d$USUBJID == 'PT3' & d$AVISIT %in% c('VIS2', 'VIS3')) | (d$USUBJID == 'PT5' & d$AVISIT == 'VIS1')
  d[!drop, ]
})"""
LONG_ROLES = {"variable": ["FEV1"], "group": "ARMCD", "subject_id": "USUBJID", "visit": "AVISIT"}
AQ = ["Ozone", "Solar.R", "Wind", "Temp"]

# Dropout type per subject and arm, written independently of the tool: the
# visits with an observed FEV1, as a 0/1 string over the 4 visits.
DROPOUT_REF = """local({
  d <- %s
  vis <- levels(d$AVISIT)
  s <- split(d, droplevels(d$USUBJID))
  code <- vapply(s, function(x) paste(as.integer(vis %%in%% x$AVISIT[!is.na(x$FEV1)]), collapse = ''), character(1))
  kind <- ifelse(code == '1111', 'complete', ifelse(code == '0000', 'all_missing',
                 ifelse(grepl('^1*0*$', code), 'monotone', 'intermittent')))
  arm <- vapply(s, function(x) as.character(x$ARMCD[1]), character(1))
  lapply(split(kind, arm), function(k) as.list(table(factor(k, c('complete', 'monotone', 'intermittent', 'all_missing')))))
})"""

# Little's test, independent: row-by-row EM (absolute tolerance on the
# log-likelihood) and the statistic as in Li (2013), Stata mcartest.
LITTLE_REF = """local({
  Y <- as.matrix(datasets::airquality[c('Ozone', 'Solar.R', 'Wind', 'Temp')])
  n <- nrow(Y); p <- ncol(Y); R <- !is.na(Y)
  mu <- colMeans(Y, na.rm = TRUE); S <- diag(apply(Y, 2, var, na.rm = TRUE))
  for (it in 1:5000) {
    T1 <- numeric(p); T2 <- matrix(0, p, p)
    for (i in seq_len(n)) {
      o <- R[i, ]; m <- !o; y <- Y[i, ]; C <- matrix(0, p, p)
      if (any(m)) {
        B <- S[m, o, drop = FALSE] %*% solve(S[o, o, drop = FALSE])
        y[m] <- mu[m] + B %*% (Y[i, o] - mu[o])
        C[m, m] <- S[m, m, drop = FALSE] - B %*% S[o, m, drop = FALSE]
      }
      T1 <- T1 + y; T2 <- T2 + tcrossprod(y) + C
    }
    mu2 <- T1 / n; S2 <- T2 / n - tcrossprod(mu2)
    step <- max(abs(c(mu2 - mu, S2 - S))); mu <- mu2; S <- S2
    if (step < 1e-11) break
  }
  St <- S * n / (n - 1); pat <- apply(R, 1, paste, collapse = ''); d2 <- 0; df <- -p
  for (k in unique(pat)) {
    i <- pat == k; o <- R[which(i)[1], ]; dv <- colMeans(Y[i, o, drop = FALSE]) - mu[o]
    d2 <- d2 + sum(i) * drop(t(dv) %*% solve(St[o, o]) %*% dv); df <- df + sum(o)
  }
  list(chi_square = d2, df = df, p = pchisq(d2, df, lower.tail = FALSE))
})"""


def req(tool, roles, args=None, na_action="available_case"):
    return {"tool_id": tool, "roles": roles, "args": args or {}, "na_action": na_action}


CASES = [
    {"name": "fev", "kind": "request", "data": FEV, "req": req(SUMMARY, LONG_ROLES)},
    {"name": "fev_ref", "kind": "code",
     "code": "d <- mmrm::fev_data; list(by = lapply(split(d, d$ARMCD), function(x) as.list(tapply(is.na(x$FEV1), x$AVISIT, sum))), "
             "n = lapply(split(d, d$ARMCD), function(x) as.list(table(x$AVISIT))))"},
    {"name": "fev_dropout_ref", "kind": "code", "code": DROPOUT_REF % FEV},
    {"name": "holes", "kind": "request", "data": FEV_HOLES, "req": req(SUMMARY, LONG_ROLES)},
    {"name": "holes_dropout_ref", "kind": "code", "code": DROPOUT_REF % FEV_HOLES},
    {"name": "visit_only", "kind": "request", "data": FEV,
     "req": req(SUMMARY, {"variable": ["FEV1"], "visit": "AVISIT"})},
    {"name": "subject_only", "kind": "request", "data": FEV,
     "req": req(SUMMARY, {"variable": ["FEV1"], "subject_id": "USUBJID"})},
    {"name": "refuse", "kind": "request", "data": "mice::nhanes2",
     "req": req(SUMMARY, {"variable": ["bmi", "chl"]}, na_action="refuse")},
    {"name": "group_na", "kind": "request", "data": "local({d <- mice::nhanes2; d$hyp2 <- d$hyp; d})",
     "req": req(SUMMARY, {"variable": ["bmi"], "group": "hyp2"})},
    {"name": "one_var", "kind": "request", "data": "mice::nhanes2", "req": req(SUMMARY, {"variable": ["chl"]})},
    {"name": "nhanes_group", "kind": "request", "data": "mice::nhanes2",
     "req": req(SUMMARY, {"variable": ["bmi", "chl"], "group": "age"}, {"overall": False})},
    {"name": "aq", "kind": "request", "data": "datasets::airquality", "req": req(MCAR, {"variable": AQ})},
    {"name": "aq_ref", "kind": "code", "code": LITTLE_REF},
    {"name": "aq_allmiss", "kind": "request",
     "data": "rbind(datasets::airquality, data.frame(Ozone = NA, Solar.R = NA, Wind = NA, Temp = NA, Month = 5L, Day = 1L))",
     "req": req(MCAR, {"variable": AQ})},
    {"name": "aq_one", "kind": "request", "data": "datasets::airquality", "req": req(MCAR, {"variable": ["Ozone"]})},
    {"name": "aq_maxit", "kind": "request", "data": "datasets::airquality",
     "req": req(MCAR, {"variable": AQ}, {"max_iter": 3})},
    {"name": "mcar_factor", "kind": "request", "data": "mice::nhanes2", "req": req(MCAR, {"variable": ["hyp", "chl"]})},
]


@pytest.fixture(scope="module")
def r_results(tmp_path_factory) -> dict:
    tmp = tmp_path_factory.mktemp("mi_tools")
    script = tmp / "tools.R"
    script.write_text(DRIVER, encoding="utf-8")
    proc = run_r(script, [str(RUNTIME_R_DIR), str(TOOLKITS_DIR), json.dumps(CASES)], home=tmp, timeout=900)
    assert proc.returncode == 0, proc.stderr[-3000:]
    return json.loads(proc.stdout)


def rows(resp, **kw):
    return [r for r in resp["outputs"] if all(r.get(k) == v for k, v in kw.items())]


def test_new_cards_are_draft_and_registered():
    cards = load_cards(TOOLKITS_DIR)
    for tool in (SUMMARY, MCAR):
        assert cards[tool]["status"] == "draft"
        assert cards[tool]["toolkit"] == "missing_data"


# ------------------------------------------------------------ missingness_summary


def test_summary_counts_by_arm_and_visit_match_base_r(r_results):
    resp, ref = r_results["fev"], r_results["fev_ref"]
    assert resp["status"] == "ok", resp
    for arm in ("PBO", "TRT"):
        for vis in ("VIS1", "VIS2", "VIS3", "VIS4"):
            (row,) = rows(resp, type="variable", group=arm, visit=vis)
            assert row["n_missing"] == ref["by"][arm][vis]
            assert row["n"] == ref["n"][arm][vis]
            assert row["n_absent"] == 0
            assert abs(row["pct_missing"] - 100 * row["n_missing"] / row["n"]) <= 1e-12


def test_summary_dropout_types_match_an_independent_count(r_results):
    for name in ("fev", "holes"):
        resp, ref = r_results[name], r_results[f"{name}_dropout_ref"]
        for arm in ("PBO", "TRT"):
            for kind, want in ref[arm].items():
                (row,) = rows(resp, type="dropout", group=arm, pattern=kind)
                assert row["n"] == (want[0] if isinstance(want, list) else want), (name, arm, kind)
        overall = sum(r["n"] for r in rows(resp, type="dropout", group="Overall"))
        assert overall == 200


def test_summary_counts_absent_subject_visit_rows(r_results):
    full, holes = r_results["fev"], r_results["holes"]
    absent = lambda resp: sum(r["n_absent"] for r in rows(resp, type="variable", group="Overall"))
    assert absent(holes) - absent(full) == 5
    (vis1,) = rows(holes, type="variable", group="Overall", visit="VIS1")
    assert vis1["n_absent"] == 2 and vis1["n"] == 198
    assert abs(vis1["pct_missing"] - 100 * (vis1["n_missing"] + 2) / 200) <= 1e-12
    assert holes["n_used"] == 795


def test_summary_visit_without_subject_has_no_absent_or_dropout(r_results):
    resp = r_results["visit_only"]
    assert resp["status"] == "ok"
    assert not rows(resp, type="dropout")
    assert all("n_absent" not in r or r["n_absent"] is None for r in resp["outputs"])


def test_summary_subject_without_visit_is_refused(r_results):
    resp = r_results["subject_only"]
    assert resp["status"] == "refused" and resp["check"] == "role_requires"


def test_summary_needs_available_case(r_results):
    resp = r_results["refuse"]
    assert resp["status"] == "needs_decision"
    assert resp["allowed_na_actions"] == ["refuse", "available_case"]


def test_summary_missing_group_is_refused(r_results):
    resp = r_results["group_na"]
    assert resp["status"] == "refused" and resp["reason"] == "missing_values"


def test_summary_one_variable_patterns_without_md_pattern(r_results):
    resp = r_results["one_var"]
    assert resp["status"] == "ok"
    assert [(r["pattern"], r["n"]) for r in rows(resp, type="pattern")] == [("complete", 15), ("chl", 10)]
    assert "mice::md.pattern" not in resp["implementation"]["calls"]


def test_summary_groups_without_overall(r_results):
    resp = r_results["nhanes_group"]
    groups = {r["group"] for r in rows(resp, type="variable")}
    assert groups == {"20-39", "40-59", "60-99"}
    assert sum(r["n_missing"] for r in rows(resp, type="variable", variable="chl")) == 10
    assert resp["implementation"]["calls"] == ["mice::md.pattern"]


# ---------------------------------------------------------------- mcar_test


def test_mcar_matches_an_independent_little_test(r_results):
    out, ref = r_results["aq"]["outputs"][0], r_results["aq_ref"]
    assert out["df"] == ref["df"]
    assert abs(out["chi_square"] - ref["chi_square"]) <= 1e-6 * ref["chi_square"]
    assert abs(out["p_value"] - ref["p"]) <= 1e-7
    assert out["em_converged"] is True


def test_mcar_leaves_out_all_missing_rows(r_results):
    a, b = r_results["aq"]["outputs"][0], r_results["aq_allmiss"]["outputs"][0]
    assert b["n_all_missing"] == 1 and b["n"] == a["n"]
    assert abs(a["chi_square"] - b["chi_square"]) <= 1e-9
    assert r_results["aq_allmiss"]["n_used"] == 154


def test_mcar_one_variable_is_refused(r_results):
    resp = r_results["aq_one"]
    assert resp["status"] == "refused" and resp["check"] == "n_columns"


def test_mcar_not_converged_is_an_error(r_results):
    resp = r_results["aq_maxit"]
    assert resp["status"] == "error" and resp["reason"] == "not_converged"


def test_mcar_factor_variable_is_refused(r_results):
    resp = r_results["mcar_factor"]
    assert resp["status"] in ("refused", "error") and resp["reason"] == "invalid_roles", resp
