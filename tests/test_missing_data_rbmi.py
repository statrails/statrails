"""TK5 M4: missing_data.reference_based_mi on a 60-patient subset of
rbmi::antidepressant_data (the jackknife runs the ANCOVA once per subject + 1,
so the full data is left to the golden tests)."""

import asyncio
import json

import pytest

from statrails.worker.datasets import prepare_dataset
from statrails.paths import RUNTIME_R_DIR, TOOLKITS_DIR, load_cards
from statrails.worker.client import Worker

from conftest import run_r
from test_export_scripts import compare, job_for, run_script
from test_missing_data_cards import DRIVER

RBMI = "missing_data.reference_based_mi"
ANCOVA = "continuous.ancova_adjusted_mean_difference"
SUBSET = ("local({d <- as.data.frame(rbmi::antidepressant_data); "
          "d <- d[d$PATIENT %in% levels(d$PATIENT)[1:60], c('PATIENT', 'VISIT', 'THERAPY', 'BASVAL', 'CHANGE')]; "
          "d$PATIENT <- droplevels(d$PATIENT); d$THERAPY <- factor(d$THERAPY, c('PLACEBO', 'DRUG')); rownames(d) <- NULL; d})")
# The subset without 5 more subject x visit rows (the first 5 rows at visit 4 or 5).
HOLES = f"local({{d <- {SUBSET}; drop <- which(d$VISIT %in% c('4', '5'))[1:5]; d[-drop, ]}})"
ROLES = {"outcome": "CHANGE", "group": "THERAPY", "subject_id": "PATIENT", "visit": "VISIT", "covariate": ["BASVAL"]}


def req(data_roles=ROLES, **args):
    return {"tool_id": RBMI, "roles": data_roles, "args": args, "na_action": "refuse"}


CASES = [
    {"name": "jr", "kind": "request", "data": SUBSET, "req": req()},
    {"name": "holes", "kind": "request", "data": HOLES, "req": req()},
    {"name": "mar", "kind": "request", "data": SUBSET, "req": req(strategy="MAR")},
    {"name": "bayes", "kind": "request", "data": SUBSET, "req": req(method="approxbayes", n_samples=3)},
    {"name": "varying", "kind": "request", "data": f"local({{d <- {SUBSET}; d$BASVAL[2] <- d$BASVAL[2] + 1; d}})", "req": req()},
    {"name": "dup", "kind": "request", "data": f"local({{d <- {SUBSET}; rbind(d, d[1, ])}})", "req": req()},
    {"name": "bad_visit", "kind": "request", "data": SUBSET, "req": req(target_visit="9")},
    {"name": "subjects", "kind": "code", "code": f"d <- {SUBSET}; list(n = length(unique(d$PATIENT)), rows = nrow(d), holes = nrow({HOLES}))"},
]


@pytest.fixture(scope="module")
def r_results(tmp_path_factory) -> dict:
    tmp = tmp_path_factory.mktemp("rbmi")
    script = tmp / "rbmi.R"
    script.write_text(DRIVER, encoding="utf-8")
    proc = run_r(script, [str(RUNTIME_R_DIR), str(TOOLKITS_DIR), json.dumps(CASES)], home=tmp, timeout=600)
    assert proc.returncode == 0, proc.stderr[-3000:]
    return json.loads(proc.stdout)


def test_card_declares_the_ancova_subtool():
    card = load_cards(TOOLKITS_DIR)[RBMI]
    assert card["subtools"] == [ANCOVA] and card["status"] == "draft"
    assert card["timeout_s"] > 0


def test_grid_is_completed_and_n_used_is_subjects_by_visits(r_results):
    resp, n = r_results["jr"], r_results["subjects"]
    assert resp["status"] == "ok", resp
    assert resp["n_used"] == n["n"] * 4
    assert resp["n_rows_added"] == n["n"] * 4 - n["rows"]


def test_deleted_rows_are_added_back(r_results):
    resp = r_results["holes"]
    assert resp["status"] == "ok", resp  # no row_count_mismatch
    assert resp["n_rows_added"] - r_results["jr"]["n_rows_added"] == 5
    assert resp["n_used"] == r_results["jr"]["n_used"]


def test_jackknife_runs_the_ancova_once_per_subject_plus_one(r_results):
    (sub,) = r_results["jr"]["implementation"]["subtools"]
    assert sub["tool_id"] == ANCOVA and sub["n_calls"] == r_results["subjects"]["n"] + 1
    assert set(r_results["jr"]["implementation"]["calls"]) >= {"rbmi::draws", "rbmi::impute", "rbmi::analyse", "rbmi::pool"}


def test_strategies_and_methods_run(r_results):
    con = lambda name: next(r for r in r_results[name]["outputs"] if r["type"] == "contrast")
    jr, mar, bayes = con("jr"), con("mar"), con("bayes")
    assert jr["strategy"] == "JR" and mar["strategy"] == "MAR" and jr["estimate"] != mar["estimate"]
    assert bayes["method"] == "approxbayes" and bayes["lcl"] < bayes["estimate"] < bayes["ucl"]


@pytest.mark.parametrize("name,reason", [("varying", "invalid_roles"), ("dup", "invalid_roles"),
                                         ("bad_visit", "invalid_arguments")])
def test_refusals(r_results, name, reason):
    assert r_results[name]["reason"] == reason, r_results[name]


def test_exported_script_reproduces_the_run(tmp_path):
    ds = prepare_dataset("rbmi60", {"source": SUBSET, "derive": {}}, cache_dir=tmp_path / "cache")
    card = load_cards(TOOLKITS_DIR)[RBMI]
    worker = Worker("ws://unused", "t", "test", {ds.id: ds}, TOOLKITS_DIR)
    test = {"roles": ROLES, "args": {}}
    result = asyncio.run(worker.run_job(job_for(card, test, ds.id, "ev_00000000000000aa")))
    resp = result["response"]
    assert resp["status"] == "ok" and resp.get("script"), resp.get("message")
    script = tmp_path / "s" / "script.R"
    script.parent.mkdir()
    script.write_text(resp["script"], encoding="utf-8")
    proc = run_script(script, script.parent / "result.json")
    assert proc.returncode == 0, proc.stderr[-2000:]
    got = json.loads((script.parent / "result.json").read_text(encoding="utf-8"))
    want = [{k: r[k] for k in ("type", "term", "visit", "estimate", "se", "lcl", "ucl", "p_value")} for r in resp["outputs"]]
    assert not compare(got, want)
