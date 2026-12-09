"""Generic precondition checks (platform A3): min_n, nonzero_variance, n_per_parameter.

Run through run_request with test cards: `testkit.two_group` (outcome +
group, optional covariate) on survival::lung, and `testkit.paired` on
datasets::sleep. Plan verification line V19 and the checks' details.
"""

import json

import pytest

from statrails.paths import RUNTIME_R_DIR

from conftest import run_r
from test_roletypes import card, paired_card, write_cards

DRIVER = r"""
args <- commandArgs(trailingOnly = TRUE)
STATRAILS_RUNTIME_DIR <- args[1]
source(file.path(STATRAILS_RUNTIME_DIR, "run_tool.R"))
echo <- function(data, roles, args) list(outputs = data.frame(n = nrow(data), v = stats::var(seq_len(nrow(data)))),
                                          n_model = nrow(data))
register_tool("testkit.two_group", echo, calls = "stats::var")
register_tool("testkit.paired", echo, calls = "stats::var")
req <- jsonlite::fromJSON(args[3], simplifyVector = FALSE)
data <- as.data.frame(if (args[4] == "lung") survival::lung else datasets::sleep)
if (args[4] == "lung") {
  data$sex <- factor(data$sex, 1:2, c("Male", "Female"))
  data$const <- 1
}
derive <- jsonlite::fromJSON(args[5], simplifyVector = FALSE)
for (name in names(derive)) data[[name]] <- eval(parse(text = derive[[name]]), envir = data, enclos = baseenv())
cat(to_json(run_request(req, data, args[2])))
"""


def run(tmp_path, card_dict: dict, roles: dict, data="lung", derive=None, args=None) -> dict:
    cards = write_cards(tmp_path / "cards", card_dict)
    script = tmp_path / "checks.R"
    script.write_text(DRIVER, encoding="utf-8")
    req = {"tool_id": card_dict["id"], "roles": roles, "args": args or {}, "na_action": "refuse"}
    proc = run_r(script, [str(RUNTIME_R_DIR), str(cards), json.dumps(req), data, json.dumps(derive or {})],
                 home=tmp_path, timeout=120)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def with_check(check: str, params: dict, on_fail="refuse", **data_roles) -> dict:
    c = card(**data_roles)
    c["preconditions"] = [{"check": check, "params": params, "on_fail": on_fail, "message": f"{check} failed."}]
    return c


AGE_BY_SEX = {"outcome": "age", "group": "sex"}


def only_check(resp) -> dict:
    assert len(resp["checks"]) == 1, resp
    return resp["checks"][0]


# ------------------------------------------------------------------- min_n


def test_min_n_per_group_passes_with_counts(tmp_path):
    resp = run(tmp_path, with_check("min_n", {"role": "outcome", "min": 50, "per": "group"}), AGE_BY_SEX)
    assert resp["status"] == "ok", resp
    ch = only_check(resp)
    assert ch["status"] == "passed" and ch["detail"] == "Male: n = 138, Female: n = 90"


def test_min_n_refuses_below_min(tmp_path):
    resp = run(tmp_path, with_check("min_n", {"role": "outcome", "min": 100, "per": "group"}), AGE_BY_SEX)
    assert resp["status"] == "refused" and resp["reason"] == "precondition_failed", resp
    assert resp["check"] == "min_n"
    assert resp["checks"][-1]["detail"] == "Male: n = 138, Female: n = 90"


def test_min_n_overall_without_role_counts_rows(tmp_path):
    resp = run(tmp_path, with_check("min_n", {"min": 229}), AGE_BY_SEX)
    assert resp["status"] == "refused" and resp["checks"][-1]["detail"] == "overall: n = 228", resp


# -------------------------------------------------------- nonzero_variance


def test_nonzero_variance_passes(tmp_path):
    resp = run(tmp_path, with_check("nonzero_variance", {"role": "outcome", "per": "group"}), AGE_BY_SEX)
    assert resp["status"] == "ok" and only_check(resp)["status"] == "passed", resp


def test_nonzero_variance_fails_on_constant_outcome(tmp_path):
    resp = run(tmp_path, with_check("nonzero_variance", {"role": "outcome", "per": "group"}),
               {"outcome": "const", "group": "sex"})
    assert resp["status"] == "refused" and resp["check"] == "nonzero_variance", resp
    assert resp["checks"][-1]["detail"] == "Male: sd 0, Female: sd 0"


def test_nonzero_variance_fails_in_one_group_only(tmp_path):
    resp = run(tmp_path, with_check("nonzero_variance", {"role": "outcome", "per": "group"}),
               {"outcome": "age", "group": "sex"}, derive={"age": "ifelse(sex == 'Female', 60, age)"})
    assert resp["status"] == "refused", resp
    detail = resp["checks"][-1]["detail"]
    assert detail.startswith("Male: sd ") and detail.endswith("Female: sd 0")


def test_nonzero_variance_on_paired_difference(tmp_path):
    """On paired data the outcome means levels[2] - levels[1]: a constant shift has no variance."""
    c = paired_card()
    c["preconditions"] = [{"check": "nonzero_variance", "params": {"role": "outcome"}, "on_fail": "refuse", "message": "x"}]
    roles = {"outcome": "extra", "subject_id": "ID", "visit": "group"}
    ok = run(tmp_path, c, roles, data="sleep")
    assert ok["status"] == "ok" and only_check(ok)["status"] == "passed", ok
    shifted = run(tmp_path, c, roles, data="sleep", derive={"extra": "ifelse(group == '2', 1, 0)"})
    assert shifted["status"] == "refused" and shifted["checks"][-1]["detail"] == "overall: sd 0", shifted


# ---------------------------------------------------------- n_per_parameter


def test_n_per_parameter_fails_naming_rows_and_coefficients(tmp_path):
    """V19: 228 rows / 1 coefficient (sex) < 300."""
    resp = run(tmp_path, with_check("n_per_parameter", {"min": 300}), AGE_BY_SEX)
    assert resp["status"] == "refused" and resp["check"] == "n_per_parameter", resp
    assert resp["checks"][-1]["detail"] == "228 rows / 1 coefficients"


def test_n_per_parameter_counts_covariates_and_warns(tmp_path):
    c = with_check("n_per_parameter", {"min": 100}, on_fail="warn", optional=["covariate"])
    resp = run(tmp_path, c, {**AGE_BY_SEX, "covariate": ["inst"]}, derive={"inst": "factor(ifelse(is.na(inst), 1, inst %% 3))"})
    assert resp["status"] == "ok", resp
    ch = only_check(resp)
    # sex (1) + inst with 3 levels (2) = 3 coefficients; 228 / 3 = 76 < 100.
    assert ch["status"] == "failed" and ch["detail"] == "228 rows / 3 coefficients"
    assert "n_per_parameter failed." in resp["warnings"]


@pytest.mark.parametrize("check", ["min_n", "nonzero_variance", "n_per_parameter"])
def test_checks_known_to_run_check(tmp_path, check):
    params = {"min": 1} if check != "nonzero_variance" else {"role": "outcome"}
    resp = run(tmp_path, with_check(check, params), AGE_BY_SEX)
    assert resp.get("reason") != "invalid_card" and only_check(resp)["status"] == "passed", resp
