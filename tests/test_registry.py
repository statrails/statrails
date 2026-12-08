"""Tool registry, declared package functions and the run-time trace check
(Verification #13-#17)."""

import asyncio
import json
import re

import pytest

from statrails.paths import RUNTIME_R_DIR, TOOLKITS_DIR, load_cards
from statrails.worker.client import Worker
from statrails.worker.runtimes import r_runtime

from conftest import run_r

KM_REQUEST = {"tool_id": "survival.km_median", "roles": {"time": "time", "event": "event", "group": "sex"},
              "args": {}, "na_action": "refuse"}

# Sources the runtime like the worker does, optionally swaps the km_median
# registration, runs one km_median request and reports whether survfit is
# still traced afterwards.
SCENARIO_R = r"""
args <- commandArgs(trailingOnly = TRUE)
STATRAILS_RUNTIME_DIR <- args[1]
source(file.path(STATRAILS_RUNTIME_DIR, "run_tool.R"))
cards_dir <- args[2]; req <- args[3]; scenario <- args[4]
data <- as.data.frame(survival::lung)
data$event <- as.integer(data$status == 2)
data$sex <- factor(data$sex, 1:2, c("Male", "Female"))
still_traced <- function() list(
  attached = inherits(get("survfit", envir = as.environment("package:survival")), "functionWithTrace"),
  namespace = inherits(get("survfit", envir = asNamespace("survival")), "functionWithTrace"))
run <- function() jsonlite::fromJSON(run_request_json(req, data, cards_dir), simplifyVector = FALSE)
real <- get("survival.km_median", envir = TOOL_REGISTRY)
out <- list()
if (scenario == "no_call") {
  # Plausible outputs without calling survfit. Its median_reached precondition
  # does call survfit, before the trace window.
  fake <- function(data, roles, args) list(
    outputs = data.frame(group = c("Male", "Female"), n_subjects = c(138L, 90L), events = c(112L, 53L),
                         median = c(270, 426), lcl = c(212, 348), ucl = c(310, 550)),
    n_model = nrow(data))
  register_tool("survival.km_median", fake, calls = "survival::survfit", replace = TRUE)
  out$resp <- run()
} else if (scenario == "throws") {
  boom <- function(data, roles, args) { survfit(Surv(time, event) ~ 1, data = data); stop("boom") }
  register_tool("survival.km_median", boom, calls = "survival::survfit", replace = TRUE)
  out$resp <- run()
  out$traced_after_error <- still_traced()
  register_tool("survival.km_median", real$fn, calls = real$calls, replace = TRUE)
  out$resp_after <- run()
} else if (scenario == "unregistered") {
  rm("survival.km_median", envir = TOOL_REGISTRY)
  out$resp <- run()
} else if (scenario == "duplicate") {
  out$error <- tryCatch({ register_tool("survival.km_median", real$fn, calls = real$calls); "" },
                        error = conditionMessage)
} else if (scenario == "exists") {
  ids <- ls(TOOL_REGISTRY)
  out$exists <- lapply(stats::setNames(ids, ids), function(id) {
    calls <- get(id, envir = TOOL_REGISTRY)$calls
    lapply(stats::setNames(calls, calls), function(call) {
      p <- split_call(call)
      exists(p$fn, envir = asNamespace(p$pkg), inherits = FALSE)
    })
  })
} else {
  out$resp <- run()
}
out$traced_at_end <- still_traced()
cat(to_json(out))
"""


def scenario(tmp_path, name: str) -> dict:
    script = tmp_path / "scenario.R"
    script.write_text(SCENARIO_R, encoding="utf-8")
    proc = run_r(script, [str(RUNTIME_R_DIR), str(TOOLKITS_DIR), json.dumps(KM_REQUEST), name], home=tmp_path, timeout=180)
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert out["traced_at_end"] == {"attached": False, "namespace": False}
    return out


def test_every_card_has_exactly_one_registration():
    """#13: registrations (as the runtime reports them) match the cards one to one."""
    cards = set(load_cards(TOOLKITS_DIR))
    assert set(r_runtime().describe()["tools"]) == cards
    counts = {}
    for f in (RUNTIME_R_DIR / "tools").glob("*.R"):
        for tool_id in re.findall(r'register_tool\(\s*"([^"]+)"', f.read_text(encoding="utf-8")):
            counts[tool_id] = counts.get(tool_id, 0) + 1
    assert counts == {tool_id: 1 for tool_id in cards}


def test_a_second_registration_is_an_error(tmp_path):
    assert "already registered" in scenario(tmp_path, "duplicate")["error"]


def test_declared_functions_exist_in_pinned_env(tmp_path):
    """#14."""
    exists = scenario(tmp_path, "exists")["exists"]
    assert set(exists) == set(load_cards(TOOLKITS_DIR))
    assert all(all(v.values()) for v in exists.values()), exists


def test_describe_reports_declarations_versions_and_citations():
    tools = r_runtime().describe()["tools"]
    km = tools["survival.km_median"]
    assert km["calls"] == ["survival::survfit"] and km["packages"] == {"survival": "3.8.6"}
    assert "survival" in km["citations"]["survival"].lower()
    assert tools["survival.rmst_difference"]["packages"] == {"survRM2": "1.0.5"}
    assert tools["survival.ph_check"]["calls"] == ["survival::coxph", "survival::cox.zph"]


def test_tool_that_skips_its_declared_function_is_refused(tmp_path):
    """#16: the median_reached precondition calls survfit, the tool function
    doesn't; the trace window covers only the tool function, so this is a mismatch."""
    resp = scenario(tmp_path, "no_call")["resp"]
    assert resp["status"] == "error" and resp["reason"] == "implementation_mismatch"
    assert resp["outputs"] == []
    assert "survival::survfit" in resp["message"]
    assert any(c.get("check") == "median_reached" for c in resp["checks"]), resp["checks"]


def test_untrace_after_a_tool_error(tmp_path):
    out = scenario(tmp_path, "throws")
    assert out["resp"]["status"] == "error" and "boom" in out["resp"]["message"]
    assert out["traced_after_error"] == {"attached": False, "namespace": False}
    after = out["resp_after"]
    assert after["status"] == "ok" and after["implementation"]["verified"] is True


def test_unregistered_tool_is_not_implemented(tmp_path):
    resp = scenario(tmp_path, "unregistered")["resp"]
    assert resp["status"] == "error" and resp["reason"] == "not_implemented"


def test_ok_response_has_implementation_and_loaded_namespaces(prepared):
    """#15 (one tool; every golden test is checked by run_golden.R) and #17."""
    worker = Worker("ws://unused", "t", "test", prepared, TOOLKITS_DIR)
    job = {"type": "job", "job_id": "j1", "card_version": "0.1.0", "dataset_id": "lung", **KM_REQUEST}
    resp = asyncio.run(worker.run_job(job))["response"]
    assert resp["status"] == "ok"
    assert resp["implementation"] == {"calls": ["survival::survfit"], "verified": True}
    assert resp["loaded_namespaces"]["survival"] == "3.8.6"
