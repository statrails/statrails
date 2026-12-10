"""The pairing step in run_request (platform A2; plan D2, D12).

A test card `testkit.paired` (data_roles.paired: true) and a test tool that
echoes the per-subject paired differences run on Student's sleep data
(datasets::sleep: `extra` hours, `group` = drug 1 / drug 2 as the visit,
`ID` = subject; 10 complete pairs). Plan verification lines V10, V11, V12, V22;
the exported script is checked against the run like tests/test_export_scripts.py.
"""

import json
import shutil
from pathlib import Path

import pytest

from statrails.paths import RUNTIME_R_DIR
from statrails.worker.datasets import prepare_dataset

from conftest import run_r
from test_export_scripts import run_script
from test_roletypes import paired_card, write_cards

# Student (1908) via datasets::sleep: drug 2 minus drug 1, per subject ID 1..10.
SLEEP_DIFF = [1.2, 2.4, 1.3, 1.3, 0.0, 1.0, 1.8, 0.8, 4.6, 1.4]
ROLES = {"outcome": "extra", "subject_id": "ID", "visit": "group"}

DRIVER = r"""
args <- commandArgs(trailingOnly = TRUE)
STATRAILS_RUNTIME_DIR <- args[1]
source(file.path(STATRAILS_RUNTIME_DIR, "run_tool.R"))
source(file.path(STATRAILS_RUNTIME_DIR, "canonical.R"))

run_paired_echo <- function(data, roles, args) {
  d <- data[[args$levels[2]]] - data[[args$levels[1]]]
  out <- data.frame(subject = as.character(data[[roles$subject_id]]), diff = d, var_diff = stats::var(d),
                    stringsAsFactors = FALSE)
  list(outputs = out, n_model = nrow(data))
}
script_paired_echo <- function(ctx) {
  list(code = sprintf(paste0(
    "d <- data[[%s]] - data[[%s]]\n",
    "result <- data.frame(subject = as.character(data[[%s]]), diff = d, var_diff = stats::var(d), stringsAsFactors = FALSE)"),
    script_lit(ctx$args$levels[2]), script_lit(ctx$args$levels[1]), script_lit(ctx$roles$subject_id)))
}
register_tool("testkit.paired", run_paired_echo, calls = "stats::var", script = script_paired_echo)

req <- jsonlite::fromJSON(args[3], simplifyVector = FALSE)
# With a prepared dataset directory (exported-script tests), the data is read
# under the data contract as the worker reads it; otherwise datasets::sleep.
data <- if (length(args) >= 5) {
  read_contract(file.path(args[5], "data.parquet"), file.path(args[5], "contract.json"))
} else {
  d <- as.data.frame(datasets::sleep)
  for (name in names(req$dataset$derive)) {
    d[[name]] <- eval(parse(text = req$dataset$derive[[name]]), envir = d, enclos = baseenv())
  }
  d
}
scenario <- args[4]
if (scenario == "drop_row") data <- data[!(data$ID == "3" & data$group == "2"), ]
if (scenario == "three_visits") {
  v3 <- data[data$group == "2", ]
  v3$extra <- v3$extra + 1
  v3$group <- "3"
  data$group <- as.character(data$group)
  data <- rbind(data, v3)
  data$extra[data$ID == "1" & data$group == "2"] <- NA   # a missing value at the unpaired visit
  data$group <- factor(data$group, c("1", "2", "3"))
}
if (scenario == "duplicate") data <- rbind(data, data[1, ])
if (scenario == "visit_not_factor") data$group <- as.integer(data$group)
if (!is.null(req$dataset)) req$dataset$hash <- dataset_hash_v2(data)
cat(to_json(run_request(req, data, args[2])))
"""


@pytest.fixture(scope="module")
def cards_dir(tmp_path_factory) -> Path:
    return write_cards(tmp_path_factory.mktemp("cards"), paired_card())


def run(tmp_path, cards_dir, scenario="sleep", args=None, na_action="refuse", dataset=None,
        data_dir: Path | None = None) -> dict:
    req = {"tool_id": "testkit.paired", "roles": ROLES, "args": args or {}, "na_action": na_action}
    if dataset is not None:
        req["dataset"] = dataset
    script = tmp_path / "pair.R"
    script.write_text(DRIVER, encoding="utf-8")
    extra = [str(data_dir)] if data_dir else []
    proc = run_r(script, [str(RUNTIME_R_DIR), str(cards_dir), json.dumps(req), scenario, *extra],
                 home=tmp_path, timeout=120)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def diffs(resp) -> dict[str, float]:
    return {r["subject"]: r["diff"] for r in resp["outputs"]}


def test_complete_pairs_difference_is_second_minus_first(tmp_path, cards_dir):
    """V22, and Student's published mean difference 1.58."""
    resp = run(tmp_path, cards_dir, args={"levels": ["1", "2"]})
    assert resp["status"] == "ok", resp
    got = diffs(resp)
    assert list(got) == [str(i) for i in range(1, 11)]
    assert [round(got[str(i)], 10) for i in range(1, 11)] == SLEEP_DIFF
    assert round(sum(SLEEP_DIFF) / 10, 10) == 1.58
    assert (resp["n_used"], resp["n_dropped"]) == (10, 0)


def test_levels_default_to_both_when_visit_has_two(tmp_path, cards_dir):
    resp = run(tmp_path, cards_dir)
    assert resp["status"] == "ok", resp
    assert [round(d, 10) for d in diffs(resp).values()] == SLEEP_DIFF


def test_incomplete_pair_refuse_needs_decision(tmp_path, cards_dir):
    """V10."""
    resp = run(tmp_path, cards_dir, "drop_row")
    assert resp["status"] == "needs_decision" and resp["reason"] == "incomplete_pairs", resp
    assert resp["incomplete_pairs"]["n_subjects"] == 1
    assert resp["incomplete_pairs"]["n_rows"] == 1
    assert resp["incomplete_pairs"]["n_missing_by_level"] == {"1": 0, "2": 1}
    assert resp["allowed_na_actions"] == ["refuse", "complete_case"]
    assert "1 subject(s)" in resp["message"]


def test_incomplete_pair_complete_case_drops_subject(tmp_path, cards_dir):
    """V11 and V12: paired counts are in subjects (n_used = pairs, n_dropped = dropped subjects); blind audit 2026-12-09."""
    resp = run(tmp_path, cards_dir, "drop_row", na_action="complete_case")
    assert resp["status"] == "ok", resp
    assert resp["n_dropped"] == 1
    assert resp["n_used"] == 9
    assert "3" not in diffs(resp)


def test_incomplete_pair_refused_when_na_policy_allows_only_refuse(tmp_path):
    strict = paired_card()
    strict["na_policy"]["outcome"] = ["refuse"]
    resp = run(tmp_path, write_cards(tmp_path / "strict", strict), "drop_row", na_action="complete_case")
    assert resp["status"] == "refused" and resp["reason"] == "incomplete_pairs", resp
    assert resp["allowed_na_actions"] == ["refuse"]


def test_missing_outcome_then_pairing_counts_one_subject(tmp_path, cards_dir):
    """A missing outcome drops its row (na_policy), then its subject's other row (pairing): one subject dropped."""
    ds = {"id": "sleep", "source": "datasets::sleep", "derive": {"extra": "ifelse(ID == '5' & group == '1', NA, extra)"}}
    refused = run(tmp_path, cards_dir, dataset=ds)
    assert refused["status"] == "needs_decision" and refused["reason"] == "missing_values", refused
    resp = run(tmp_path, cards_dir, dataset=ds, na_action="complete_case")
    assert resp["status"] == "ok", resp
    assert (resp["n_used"], resp["n_dropped"]) == (9, 1)  # 10 subjects - subject 5


def test_outcome_missing_at_both_visits_counts_the_subject(tmp_path, cards_dir):
    """Blind audit: a subject losing both rows to the na_policy is still counted as one dropped subject."""
    ds = {"id": "sleep", "source": "datasets::sleep", "derive": {"extra": "ifelse(ID == '5', NA, extra)"}}
    resp = run(tmp_path, cards_dir, dataset=ds, na_action="complete_case")
    assert resp["status"] == "ok", resp
    assert (resp["n_used"], resp["n_dropped"]) == (9, 1)
    assert "5" not in diffs(resp)


@pytest.mark.parametrize("ids", ["ID == '3' & group == '2'", "ID == '3'"])
def test_missing_visit_is_refused_before_level_selection(tmp_path, cards_dir, ids):
    """Blind audit finding 2: a missing visit (one row, or all of a subject's rows) refuses, even under complete_case."""
    ds = {"id": "sleep", "source": "datasets::sleep",
          "derive": {"group": f"factor(ifelse({ids}, NA, as.character(group)), c('1', '2'))"}}
    for na_action in ("refuse", "complete_case"):
        resp = run(tmp_path, cards_dir, dataset=ds, na_action=na_action, args={"levels": ["1", "2"]})
        assert resp["status"] == "refused" and resp["reason"] == "missing_values", resp
        assert resp["affected_roles"] == ["visit"] and "pairing role(s) visit" in resp["message"]


def test_three_visits_need_levels(tmp_path, cards_dir):
    resp = run(tmp_path, cards_dir, "three_visits")
    assert resp["status"] == "error" and resp["reason"] == "invalid_arguments", resp
    assert "'levels' is required" in resp["message"] and "1, 2, 3" in resp["message"]


def test_three_visits_pair_chosen_levels_only(tmp_path, cards_dir):
    """Rows at the unpaired visit take no part: its missing value triggers no decision and isn't counted."""
    resp = run(tmp_path, cards_dir, "three_visits", args={"levels": ["1", "3"]})
    assert resp["status"] == "ok", resp
    assert [round(d, 10) for d in diffs(resp).values()] == [round(d + 1, 10) for d in SLEEP_DIFF]
    assert (resp["n_used"], resp["n_dropped"]) == (10, 0)


@pytest.mark.parametrize("levels, text", [
    (["1", "9"], "'9' is not a level"),
    (["3", "1"], "visit order"),
    (["2", "2"], "two different levels"),
])
def test_bad_levels_refused(tmp_path, cards_dir, levels, text):
    resp = run(tmp_path, cards_dir, "three_visits", args={"levels": levels})
    assert resp["status"] == "error" and resp["reason"] == "invalid_arguments", resp
    assert text in resp["message"]


def test_duplicate_subject_visit_refused(tmp_path, cards_dir):
    resp = run(tmp_path, cards_dir, "duplicate")
    assert resp["status"] == "error" and resp["reason"] == "invalid_data", resp
    assert "Subject '1'" in resp["message"]


def test_visit_must_be_factor(tmp_path, cards_dir):
    resp = run(tmp_path, cards_dir, "visit_not_factor")
    assert resp["status"] == "error" and resp["reason"] == "invalid_roles", resp


@pytest.mark.parametrize("derive, na_action, n_used", [
    ({}, "refuse", 10),
    ({"extra": "ifelse(ID == '5' & group == '1', NA, extra)"}, "complete_case", 9),
])
def test_exported_script_reproduces_paired_run(tmp_path, cards_dir, derive, na_action, n_used):
    """The script inlines pair_rows and its row-count check runs on the paired data."""
    # The script reads data.parquet + contract.json beside it: prepare them there.
    out_dir = tmp_path / "script"
    prepared = prepare_dataset("sleep", {"source": "datasets::sleep", **({"derive": derive} if derive else {})},
                               cache_dir=tmp_path / "cache")
    shutil.copytree(prepared.out_dir, out_dir)
    resp = run(tmp_path, cards_dir, dataset=prepared.job_dataset(), na_action=na_action, data_dir=out_dir)
    assert resp["status"] == "ok" and resp["n_used"] == n_used, resp
    script = resp["script"]
    assert "pair_rows <- function" in script
    assert f"stopifnot(nrow(data) == {n_used}L)" in script
    (out_dir / "script.R").write_text(script, encoding="utf-8")
    proc = run_script(out_dir / "script.R", out_dir / "result.json")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    got = json.loads((out_dir / "result.json").read_text(encoding="utf-8"))
    assert [(r["subject"], r["diff"], r["var_diff"]) for r in got] == [
        (r["subject"], r["diff"], r["var_diff"]) for r in resp["outputs"]]
