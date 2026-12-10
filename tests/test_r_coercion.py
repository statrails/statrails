"""J6: coercing a character/logical group-like column to a factor is reported
as a response warning naming the reference level."""

import json

import pytest

from statrails.paths import RUNTIME_R_DIR, TOOLKITS_DIR

from conftest import run_r as run_rscript

R_SCRIPT = r"""
args <- commandArgs(trailingOnly = TRUE)
STATRAILS_RUNTIME_DIR <- args[1]
source(file.path(STATRAILS_RUNTIME_DIR, "run_tool.R"))
data <- as.data.frame(survival::lung)
data$event <- as.integer(data$status == 2)
sex_code <- data$sex
data$sex <- switch(args[4],
  factor = factor(sex_code, 1:2, c("Male", "Female")),
  character = c("Male", "Female")[sex_code],
  mixedcase = c("Male", "female")[sex_code]
)
cat(run_request_json(args[3], data, args[2]))
"""


def run_r(tmp_path, req: dict, sex: str) -> dict:
    script = tmp_path / "coerce.R"
    script.write_text(R_SCRIPT, encoding="utf-8")
    proc = run_rscript(script, [str(RUNTIME_R_DIR), str(TOOLKITS_DIR), json.dumps(req), sex], home=tmp_path, timeout=120)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


KM = {"tool_id": "survival.km_median", "roles": {"time": "time", "event": "event", "group": "sex"}, "args": {}}
COX = {"tool_id": "survival.cox_hr_unadjusted", "roles": {"time": "time", "event": "event", "exposure": "sex"},
       "args": {"reference": "Male"}}


def coercion_warnings(resp):
    return [w for w in resp["warnings"] if "not a factor" in w]


def test_character_group_warns_with_c_order_reference(tmp_path):
    resp = run_r(tmp_path, KM, "character")
    assert resp["status"] == "ok"
    (w,) = coercion_warnings(resp)
    assert "group 'sex' was character" in w
    assert "levels in C (byte) order (Female, Male)" in w
    assert "'Female' is the reference level" in w


def test_mixed_case_levels_follow_byte_order(tmp_path):
    """C collation: uppercase sorts before lowercase, whatever the system locale."""
    resp = run_r(tmp_path, KM, "mixedcase")
    assert resp["status"] == "ok"
    (w,) = coercion_warnings(resp)
    assert "levels in C (byte) order (Male, female)" in w
    assert "'Male' is the reference level" in w
    assert [o["group"] for o in resp["outputs"]] == ["Male", "female"]


def test_character_exposure_with_reference_arg_credits_the_argument(tmp_path):
    resp = run_r(tmp_path, COX, "character")
    assert resp["status"] == "ok"
    (w,) = coercion_warnings(resp)
    assert "the reference level 'Male' comes from the reference argument" in w
    assert [o["term"] for o in resp["outputs"]] == ["Female"]


@pytest.mark.parametrize("req", [KM, COX], ids=["km_median", "cox_hr_unadjusted"])
def test_factor_column_has_no_coercion_warning(tmp_path, req):
    resp = run_r(tmp_path, req, "factor")
    assert resp["status"] == "ok"
    assert coercion_warnings(resp) == []
