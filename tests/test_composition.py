"""Composition: run_subtool, register_tool(..., subtools), implementation.subtools (TK4 M1).

Test tools registered by an R driver (as tests/test_pairing.py does):

- testkit.leaf_mean   calls stats::var (and reports the mean); refuses n < 3
- testkit.leaf_median calls stats::median
- testkit.comp        no calls of its own; runs leaf_mean on every `variable`
                      column and, when mode == 'both', leaf_median too
- testkit.comp_own    calls stats::mad itself and runs leaf_mean (disjoint calls:
                      nested tracing)
- testkit.comp_overlap  calls stats::var itself and runs leaf_mean (overlap: error)
- testkit.comp_skip   declares leaf_median unconditionally but never runs it
- testkit.comp_rogue  runs leaf_median without declaring it

Each rule has a failing and a passing case, so disabling the guard fails a test.
"""

import json
from pathlib import Path

import pytest
import yaml

from statrails.paths import RUNTIME_R_DIR, TOOLKITS_DIR, load_cards

from conftest import R_WRITE_PREPARED, run_r
from test_categorical_platform import tcard
from test_export_scripts import compare, copy_data, run_script
from test_roletypes import write_cards

NUM = {"variable": "numeric"}
LEAF_NA = {"outcome": ["refuse", "complete_case"], "group": ["refuse", "complete_case"]}
COMP_NA = {"variable": ["refuse", "complete_case", "available_case"], "group": ["refuse", "complete_case"]}
MODE = {"name": "mode", "type": "string", "default": "mean", "allowed": ["mean", "both"]}


def leaf(name):
    return tcard(name, ["outcome"], ["group"], {"outcome": "numeric"}, na_policy=LEAF_NA,
                 preconditions=[{"check": "min_n", "params": {"role": "outcome", "min": 3}, "on_fail": "refuse",
                                 "message": "Needs 3 values."}])


def comp(name, subtools, arguments=()):
    c = tcard(name, ["variable"], ["group"], NUM, arguments=arguments, na_policy=COMP_NA)
    c["subtools"] = subtools
    return c


CARDS = [
    leaf("leaf_mean"), leaf("leaf_median"),
    comp("comp", ["testkit.leaf_mean", "testkit.leaf_median"], [MODE]),
    comp("comp_own", ["testkit.leaf_mean"]),
    comp("comp_overlap", ["testkit.leaf_mean"]),
    comp("comp_skip", ["testkit.leaf_mean", "testkit.leaf_median"]),
    comp("comp_rogue", ["testkit.leaf_mean"]),
]

DRIVER = R_WRITE_PREPARED + r"""
args <- commandArgs(trailingOnly = TRUE)
STATRAILS_RUNTIME_DIR <- args[1]
source(file.path(STATRAILS_RUNTIME_DIR, "run_tool.R"))
source(file.path(STATRAILS_RUNTIME_DIR, "canonical.R"))
cards_dir <- args[2]
cases <- jsonlite::fromJSON(args[3], simplifyVector = FALSE)
prepared_dir <- args[4]

leaf_mean <- function(data, roles, args) {
  y <- data[[roles$outcome]]
  list(outputs = data.frame(mean = mean(y), var = stats::var(y), n = length(y)), n_model = nrow(data))
}
leaf_median <- function(data, roles, args) {
  list(outputs = data.frame(median = stats::median(data[[roles$outcome]])), n_model = nrow(data))
}
script_leaf_mean <- function(ctx) {
  list(code = sprintf("y <- data[[%s]]\nresult <- data.frame(mean = mean(y), var = stats::var(y), n = length(y))",
                      script_lit(ctx$roles$outcome)))
}
register_tool("testkit.leaf_mean", leaf_mean, calls = "stats::var", script = script_leaf_mean)
register_tool("testkit.leaf_median", leaf_median, calls = "stats::median")

# Runs leaf_mean (and leaf_median with mode = both) on each variable; inferential-style
# subtools get complete_case, as the composition contract says.
comp_fn <- function(data, roles, args) {
  rows <- lapply(roles$variable, function(v) {
    sub_roles <- list(outcome = v)
    cols <- v
    if (!is.null(roles$group)) { sub_roles$group <- roles$group; cols <- c(v, roles$group) }
    m <- run_subtool("testkit.leaf_mean", data[cols], sub_roles, na_action = "complete_case")
    out <- data.frame(variable = v, mean = m$outputs$mean, var = m$outputs$var, n_dropped = m$record$n_dropped)
    if (identical(args$mode, "both")) {
      out$median <- run_subtool("testkit.leaf_median", data[cols], sub_roles, na_action = "complete_case")$outputs$median
    }
    out
  })
  list(outputs = do.call(rbind, rows), n_model = nrow(data))
}
script_comp <- function(ctx) {
  helpers <- character()
  blocks <- lapply(ctx$roles$variable, function(v) {
    sub_roles <- list(outcome = v)
    if (!is.null(ctx$roles$group)) sub_roles$group <- ctx$roles$group
    sub <- script_subtool("testkit.leaf_mean", ctx, roles = sub_roles, na_action = "complete_case")
    helpers <<- c(helpers, sub$helpers)
    c(paste("m <-", sub$code),
      sprintf("rows[[%s]] <- data.frame(variable = %s, mean = m$mean, var = m$var, n_dropped = sum(is.na(data[[%s]])))",
              script_lit(v), script_lit(v), script_lit(v)))
  })
  list(helpers = unique(helpers),
       code = paste(c("rows <- list()", unlist(blocks), "result <- do.call(rbind, unname(rows))"), collapse = "\n"))
}
register_tool("testkit.comp", comp_fn, script = script_comp,
              subtools = list("testkit.leaf_mean" = NULL, "testkit.leaf_median" = "mode == 'both'"))

register_tool("testkit.comp_own", function(data, roles, args) {
  v <- roles$variable[1]
  m <- run_subtool("testkit.leaf_mean", data[v], list(outcome = v))
  list(outputs = data.frame(mean = m$outputs$mean, mad = stats::mad(data[[v]])), n_model = nrow(data))
}, calls = "stats::mad", subtools = "testkit.leaf_mean")

register_tool("testkit.comp_overlap", function(data, roles, args) {
  v <- roles$variable[1]
  s <- stats::var(data[[v]])
  m <- run_subtool("testkit.leaf_mean", data[v], list(outcome = v))
  list(outputs = data.frame(mean = m$outputs$mean, s = s), n_model = nrow(data))
}, calls = "stats::var", subtools = "testkit.leaf_mean")

register_tool("testkit.comp_skip", function(data, roles, args) {
  v <- roles$variable[1]
  m <- run_subtool("testkit.leaf_mean", data[v], list(outcome = v))
  list(outputs = data.frame(mean = m$outputs$mean), n_model = nrow(data))
}, subtools = c("testkit.leaf_mean", "testkit.leaf_median"))

register_tool("testkit.comp_rogue", function(data, roles, args) {
  v <- roles$variable[1]
  m <- run_subtool("testkit.leaf_median", data[v], list(outcome = v))
  list(outputs = data.frame(median = m$outputs$median), n_model = nrow(data))
}, subtools = "testkit.leaf_mean")

out <- list()
for (case in cases) {
  res <- tryCatch({
    if (case$kind == "request") {
      data <- eval(parse(text = case$data), envir = globalenv())
      req <- case$req
      if (!is.null(req$dataset)) req$dataset$hash <- dataset_hash_v2(as.data.frame(data))
      if (!is.null(req$dataset$source)) write_prepared(as.data.frame(data), file.path(prepared_dir, case$name), req$dataset$hash)
      r <- run_request(req, data, cards_dir)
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

# x1 has 2 NAs; x2 is complete; g has 2 levels.
DATA = ("data.frame(x1 = c(1, 2, NA, 4, 5, NA, 7, 8), x2 = c(2, 4, 6, 8, 10, 12, 14, 16), "
        "g = factor(rep(c('a', 'b'), 4)))")
SOURCE = "data.frame(x1 = c(1, 2, NA, 4, 5, NA, 7, 8), x2 = c(2, 4, 6, 8, 10, 12, 14, 16), g = factor(rep(c('a', 'b'), 4)))"
TINY = "data.frame(x1 = c(1, 2), x2 = c(3, 4))"


def req(tool, roles, args=None, na_action="refuse", dataset=None):
    r = {"tool_id": f"testkit.{tool}", "roles": roles, "args": args or {}, "na_action": na_action}
    if dataset:
        r["dataset"] = dataset
    return r


VARS = {"variable": ["x1", "x2"], "group": "g"}

CASES = [
    {"name": "comp_mean", "kind": "request", "data": DATA, "req": req("comp", VARS, na_action="available_case")},
    {"name": "comp_both", "kind": "request", "data": DATA, "req": req("comp", VARS, {"mode": "both"}, "available_case")},
    {"name": "comp_five", "kind": "request", "data": DATA,
     "req": req("comp", {"variable": ["x1", "x2", "x1b", "x2b", "x2c"]}, na_action="available_case"),
     "note": "five variables -> five leaf_mean calls"},
    {"name": "comp_own", "kind": "request", "data": DATA, "req": req("comp_own", {"variable": "x2"})},
    {"name": "comp_overlap", "kind": "request", "data": DATA, "req": req("comp_overlap", {"variable": "x2"})},
    {"name": "comp_skip", "kind": "request", "data": DATA, "req": req("comp_skip", {"variable": "x2"})},
    {"name": "comp_rogue", "kind": "request", "data": DATA, "req": req("comp_rogue", {"variable": "x2"})},
    {"name": "comp_refuse", "kind": "request", "data": TINY, "req": req("comp", {"variable": ["x1", "x2"]})},
    {"name": "comp_script", "kind": "request", "data": SOURCE,
     "req": req("comp", VARS, na_action="available_case", dataset={"id": "inline", "source": SOURCE, "derive": {}})},
    {"name": "outside_run", "kind": "code",
     "code": "tryCatch({run_subtool('testkit.leaf_mean', data.frame(y = 1:3), list(outcome = 'y')); 'ran'}, error = conditionMessage)"},
    {"name": "describe", "kind": "code",
     "code": "describe_runtime()$tools[c('testkit.comp', 'testkit.comp_own')]"},
    {"name": "register_no_calls", "kind": "code",
     "code": "tryCatch({register_tool('testkit.nothing', leaf_mean); 'registered'}, error = conditionMessage)"},
    {"name": "register_bad_subtool_condition", "kind": "code",
     "code": "tryCatch({register_tool('testkit.bad', leaf_mean, subtools = list('testkit.leaf_mean' = 'mode ==')); 'registered'}, error = conditionMessage)"},
    {"name": "register_replace", "kind": "code",
     "code": "register_tool('testkit.leaf_median', leaf_mean, calls = 'stats::var', replace = TRUE); "
             "r <- identical(registered_tool('testkit.leaf_median')$fn, leaf_mean); "
             "register_tool('testkit.leaf_median', leaf_median, calls = 'stats::median', replace = TRUE); r"},
]


@pytest.fixture(scope="module")
def cards_dir(tmp_path_factory) -> Path:
    return write_cards(tmp_path_factory.mktemp("cards"), *CARDS)


@pytest.fixture(scope="module")
def r_results(tmp_path_factory, cards_dir) -> dict:
    tmp = tmp_path_factory.mktemp("comp")
    script = tmp / "comp.R"
    # comp_five binds copies of the columns under other names.
    driver = DRIVER.replace("data <- eval(parse(text = case$data), envir = globalenv())",
                            "data <- eval(parse(text = case$data), envir = globalenv())\n"
                            "      if (case$name == 'comp_five') { data$x1b <- data$x1; data$x2b <- data$x2; data$x2c <- data$x2 }")
    script.write_text(driver, encoding="utf-8")
    proc = run_r(script, [str(RUNTIME_R_DIR), str(cards_dir), json.dumps(CASES), str(tmp / "prepared")], home=tmp, timeout=300)
    assert proc.returncode == 0, proc.stderr[-3000:]
    results = json.loads(proc.stdout)
    results["_prepared"] = str(tmp / "prepared")
    return results


def subtools(resp) -> dict:
    return {s["tool_id"]: s for s in resp["implementation"]["subtools"]}


# ------------------------------------------------------- implementation.subtools


def test_subtool_listed_with_version_calls_and_n_calls(r_results):
    resp = r_results["comp_mean"]
    assert resp["status"] == "ok", resp
    subs = subtools(resp)
    assert list(subs) == ["testkit.leaf_mean"]
    s = subs["testkit.leaf_mean"]
    assert s["card_version"] == "0.1.0" and s["calls"] == ["stats::var"] and s["n_calls"] == 2
    # The composing tool has no calls of its own.
    assert resp["implementation"]["calls"] == [] and resp["implementation"]["verified"] is True


def test_conditional_subtool_runs_only_when_its_condition_holds(r_results):
    assert "testkit.leaf_median" not in subtools(r_results["comp_mean"])
    both = subtools(r_results["comp_both"])
    assert both["testkit.leaf_median"]["n_calls"] == 2 and both["testkit.leaf_median"]["calls"] == ["stats::median"]


def test_repeated_calls_collapse_to_one_entry(r_results):
    resp = r_results["comp_five"]
    assert resp["status"] == "ok", resp
    entries = resp["implementation"]["subtools"]
    assert len(entries) == 1 and entries[0]["n_calls"] == 5


def test_subtool_na_action_and_n_dropped(r_results):
    """The composing tool chose complete_case for the subtool: x1's 2 NAs are dropped there,
    while the parent (available_case) kept them."""
    resp = r_results["comp_mean"]
    assert resp["n_dropped"] == 0 and resp["n_used"] == 8
    rows = {r["variable"]: r for r in resp["outputs"]}
    assert rows["x1"]["n_dropped"] == 2 and rows["x2"]["n_dropped"] == 0
    assert rows["x1"]["mean"] == pytest.approx(27 / 6)


def test_declared_subtool_never_run_is_implementation_mismatch(r_results):
    resp = r_results["comp_skip"]
    assert resp["status"] == "error" and resp["reason"] == "implementation_mismatch", resp
    assert "testkit.leaf_median" in resp["message"]


def test_undeclared_subtool_is_refused(r_results):
    resp = r_results["comp_rogue"]
    assert resp["status"] == "error" and resp["reason"] == "invalid_tool", resp
    assert "testkit.leaf_median" in resp["message"] and resp["subtool"] == "testkit.leaf_median"


def test_overlapping_calls_error_names_them(r_results):
    resp = r_results["comp_overlap"]
    assert resp["status"] == "error" and resp["reason"] == "invalid_tool", resp
    assert "stats::var" in resp["message"]


def test_nested_tracing_verifies_both_sets(r_results):
    resp = r_results["comp_own"]
    assert resp["status"] == "ok", resp
    assert resp["implementation"]["calls"] == ["stats::mad"]
    assert subtools(resp)["testkit.leaf_mean"]["calls"] == ["stats::var"]
    assert resp["outputs"][0]["mean"] == pytest.approx(9.0)


def test_subtool_refusal_becomes_parents_with_subtool_id(r_results):
    resp = r_results["comp_refuse"]
    assert resp["status"] == "refused" and resp["reason"] == "precondition_failed", resp
    assert resp["check"] == "min_n" and resp["subtool"] == "testkit.leaf_mean"


def test_run_subtool_outside_a_run_errors(r_results):
    assert "only" in r_results["outside_run"]


def test_describe_lists_subtools_and_conditions(r_results):
    d = r_results["describe"]
    assert d["testkit.comp"]["subtools"] == ["testkit.leaf_mean", "testkit.leaf_median"]
    assert d["testkit.comp"]["subtool_conditions"] == {"testkit.leaf_median": "mode == 'both'"}
    assert d["testkit.comp"]["calls"] == []
    assert d["testkit.comp_own"]["subtools"] == ["testkit.leaf_mean"] and "subtool_conditions" not in d["testkit.comp_own"]


def test_register_tool_rules(r_results):
    assert "calls" in r_results["register_no_calls"]
    assert r_results["register_bad_subtool_condition"] != "registered"
    assert r_results["register_replace"] is True


# ------------------------------------------------------------- exported script


def test_composed_script_reproduces_outputs(r_results, tmp_path):
    resp = r_results["comp_script"]
    assert resp["status"] == "ok", resp
    script = resp["script"]
    assert "available_case" in script
    path = tmp_path / "script.R"
    path.write_text(script, encoding="utf-8")
    copy_data(Path(r_results["_prepared"]) / "comp_script", tmp_path)
    proc = run_script(path, tmp_path / "result.json")
    assert proc.returncode == 0, proc.stderr[-2000:]
    got = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    assert not compare(got, resp["outputs"])
    # Package pins come from the parent's and the subtools' applied calls.
    assert 'stats = ' in script.split("pins <- ", 1)[1].split("\n", 1)[0]


# ------------------------------------------------------------- card cache


CACHE_DRIVER = r"""
args <- commandArgs(trailingOnly = TRUE)
STATRAILS_RUNTIME_DIR <- args[1]
source(file.path(STATRAILS_RUNTIME_DIR, "run_tool.R"))
a <- load_card("testkit.leaf_mean", args[2])$version
b <- load_card("testkit.leaf_mean", args[3])$version
a2 <- load_card("testkit.leaf_mean", args[2])$version
cat(to_json(list(a = a, b = b, a2 = a2)))
"""


def test_card_cache_is_keyed_on_cards_dir(tmp_path):
    one = write_cards(tmp_path / "one", leaf("leaf_mean"))
    other = leaf("leaf_mean")
    other["version"] = "0.2.0"
    two = write_cards(tmp_path / "two", other)
    script = tmp_path / "cache.R"
    script.write_text(CACHE_DRIVER, encoding="utf-8")
    proc = run_r(script, [str(RUNTIME_R_DIR), str(one), str(two)], home=tmp_path, timeout=120)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == {"a": "0.1.0", "b": "0.2.0", "a2": "0.1.0"}


# ------------------------------------------------------- card / registry agreement


def subtool_mismatches(cards: dict, described: dict) -> list[str]:
    """Card `subtools` vs the registered subtools (run_tool.R --describe)."""
    out = []
    for tool_id, card in cards.items():
        want = sorted(card.get("subtools") or [])
        got = sorted((described.get(tool_id) or {}).get("subtools") or [])
        if want != got:
            out.append(f"{tool_id}: card {want}, registered {got}")
    return out


@pytest.fixture(scope="module")
def shipped_describe(tmp_path_factory) -> dict:
    home = tmp_path_factory.mktemp("describe")
    proc = run_r(RUNTIME_R_DIR / "run_tool.R", ["--describe"], home=home, timeout=300)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)["tools"]


def test_shipped_cards_agree_with_registry_on_subtools(shipped_describe):
    assert subtool_mismatches(load_cards(TOOLKITS_DIR), shipped_describe) == []


def test_subtool_disagreement_is_detected(shipped_describe):
    cards = load_cards(TOOLKITS_DIR)
    some = next(iter(cards))
    cards[some] = {**cards[some], "subtools": ["descriptive.summary_continuous"]}
    assert subtool_mismatches(cards, shipped_describe) == [
        f"{some}: card ['descriptive.summary_continuous'], registered []"]


def test_card_subtools_field_is_a_list_of_tool_ids():
    for card in load_cards(TOOLKITS_DIR).values():
        subs = card.get("subtools")
        if subs is not None:
            assert isinstance(subs, list) and all(isinstance(s, str) and s.count(".") == 1 for s in subs), card["id"]
            assert yaml.safe_dump(subs)
