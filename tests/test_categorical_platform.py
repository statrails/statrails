"""Platform deltas for the categorical toolkit (TK3 M1).

- conditional `calls` in register_tool (resolution Q1)
- numeric min/max in dataset metadata and search signatures (Q2)
- role types binary / count / ordinal and the person_time role
- precondition `redirect` (Q4)
- checks expected_counts, outcome_both_levels, positive, overdispersion,
  sparse_strata; events_per_parameter on the rarer outcome level (Q8)
- outcome_level, logical outcome coercion, script_outcome_event()

Every check test asserts both the failing and the passing case, so each one
fails if its predicate is disabled (made to always pass or always fail).
R-side cases run in one R process (module fixture `r_results`).
"""

import json

import pytest

from statrails.paths import RUNTIME_R_DIR
from statrails.roletypes import CardError, check_card, role_types
from statrails.search import signature_from_metadata
from statrails.server.validation import ValidationError, validate_run

from conftest import run_r
from test_roletypes import write_cards


def tcard(name: str, required, optional=(), types=None, arguments=(), preconditions=(), na_policy=None) -> dict:
    return {
        "id": f"testkit.{name}", "version": "0.1.0", "title": name, "description": name,
        "data_roles": {"required": list(required), "optional": list(optional), "types": types or {}},
        "arguments": list(arguments), "na_policy": na_policy or {}, "preconditions": list(preconditions),
    }


OUTCOME_LEVEL = {"name": "outcome_level", "type": "string", "default": None, "doc": "level counted as the event"}

CARDS = [
    tcard("cond", ["outcome"], ["strata"], {"outcome": "numeric"},
          arguments=[{"name": "method", "type": "string", "default": "a", "allowed": ["a", "b"]},
                     {"name": "skip", "type": "string", "default": "no", "allowed": ["no", "median", "mad"]}]),
    tcard("epv", ["outcome", "group", "covariate"], types={"outcome": "binary"}, arguments=[OUTCOME_LEVEL],
          preconditions=[{"check": "events_per_parameter", "params": {"min": 10}, "on_fail": "warn",
                          "message": "Too few events per coefficient."}]),
    tcard("both", ["outcome", "group"], types={"outcome": "binary"}, arguments=[OUTCOME_LEVEL],
          preconditions=[{"check": "outcome_both_levels", "params": {"per": "group"}, "on_fail": "refuse",
                          "redirect": "testkit.exact", "message": "A group has no events or no non-events."}]),
    tcard("assoc", ["outcome", "group"], types={"outcome": "factor"},
          preconditions=[{"check": "expected_counts", "params": {"min": 5, "max_share": 0.2, "per": "group"},
                          "on_fail": "warn", "redirect": "testkit.fisher",
                          "message": "Expected counts are small; use Fisher's exact test."}]),
    tcard("rate", ["outcome", "group"], ["person_time"], types={"outcome": "count"},
          preconditions=[{"check": "positive", "params": {"role": "person_time"}, "applies_when": "!is.null(person_time)",
                          "on_fail": "refuse", "message": "person_time must be > 0."},
                         {"check": "overdispersion", "params": {"max_ratio": 1.5}, "on_fail": "warn",
                          "redirect": "testkit.negbin", "message": "Overdispersed counts; use negative binomial."}]),
    tcard("strat", ["outcome", "group", "strata"], types={"outcome": "binary"},
          preconditions=[{"check": "sparse_strata", "params": {"min_per_stratum": 2, "per": "group"},
                          "on_fail": "warn", "message": "Sparse strata."}]),
]

DRIVER = r"""
args <- commandArgs(trailingOnly = TRUE)
STATRAILS_RUNTIME_DIR <- args[1]
source(file.path(STATRAILS_RUNTIME_DIR, "run_tool.R"))
source(file.path(STATRAILS_RUNTIME_DIR, "canonical.R"))
source(file.path(STATRAILS_RUNTIME_DIR, "prepare_dataset.R"))
cards_dir <- args[2]
cases <- jsonlite::fromJSON(args[3], simplifyVector = FALSE)

run_cond <- function(data, roles, args) {
  y <- data[[roles$outcome]]
  v <- stats::var(y)
  if (args$method == "a" && args$skip != "median") v <- v + stats::median(y)
  if (!is.null(roles$strata) && args$skip != "mad") v <- v + stats::mad(y)
  list(outputs = data.frame(value = v), n_model = nrow(data))
}
register_tool("testkit.cond", run_cond,
              calls = list("stats::var" = NULL, "stats::median" = "method == 'a'", "stats::mad" = "!is.null(strata)"))

run_echo <- function(data, roles, args) {
  ev <- event_indicator(roles, data, args)
  list(outputs = data.frame(n = nrow(data), events = sum(ev), v = stats::var(seq_len(nrow(data)))), n_model = nrow(data))
}
for (id in c("epv", "both", "assoc", "rate", "strat")) register_tool(paste0("testkit.", id), run_echo, calls = "stats::var")

out <- list()
for (case in cases) {
  res <- tryCatch({
    if (case$kind == "request") {
      data <- eval(parse(text = case$data), envir = globalenv())
      run_request(case$req, data, cards_dir)
    } else {
      eval(parse(text = case$code), envir = globalenv())
    }
  }, error = function(e) list(r_error = conditionMessage(e)))
  out[[case$name]] <- res
}
cat(to_json(out))
"""

# Data builders (R expressions).
BIN_80_20 = ("data.frame(y = factor(rep(c('no', 'yes'), c(20, 80)), levels = c('no', 'yes')), "
             "g = factor(rep(c('A', 'B'), 50)), x = rep(1:4, 25))")
BIN_GROUP_NO_EVENTS = "data.frame(y = c(0, 0, 0, 0, 1, 0), g = factor(c('A', 'A', 'A', 'B', 'B', 'B')))"
BIN_BOTH_OK = "data.frame(y = c(0, 1, 0, 1, 1, 0), g = factor(c('A', 'A', 'A', 'B', 'B', 'B')))"
ASSOC_SPARSE = "data.frame(y = factor(c(rep('r', 8), 'n', 'n')), g = factor(rep(c('A', 'B'), 5)))"
ASSOC_OK = "data.frame(y = factor(rep(c('r', 'n'), each = 50)), g = factor(rep(c('A', 'B'), 50)))"
QUINE = "MASS::quine"
COUNTS_EVEN = "data.frame(y = rep(c(2, 3), 20), g = factor(rep(c('A', 'B'), each = 20)), pt = 1)"
COUNTS_ZERO_PT = "data.frame(y = rep(c(2, 3), 20), g = factor(rep(c('A', 'B'), each = 20)), pt = c(0, rep(1, 39)))"
STRAT_SPARSE = ("data.frame(y = rep(0:1, 5), g = factor(rep(c('A', 'B'), 5)), "
                "s = factor(c(rep('s1', 9), 's2')))")
STRAT_OK = "data.frame(y = rep(0:1, 6), g = factor(rep(c('A', 'A', 'B', 'B'), 3)), s = factor(rep(c('s1', 's2'), each = 6)))"


def req(tool, roles, args=None, na_action="refuse"):
    return {"tool_id": f"testkit.{tool}", "roles": roles, "args": args or {}, "na_action": na_action}


CASES = [
    # conditional calls
    {"name": "cond_a", "kind": "request", "data": "data.frame(y = c(1, 2, 4, 8), s = factor(c('p', 'p', 'q', 'q')))",
     "req": req("cond", {"outcome": "y"}, {"method": "a"})},
    {"name": "cond_b", "kind": "request", "data": "data.frame(y = c(1, 2, 4, 8))",
     "req": req("cond", {"outcome": "y"}, {"method": "b"})},
    {"name": "cond_skip_required", "kind": "request", "data": "data.frame(y = c(1, 2, 4, 8))",
     "req": req("cond", {"outcome": "y"}, {"method": "a", "skip": "median"})},
    {"name": "cond_strata", "kind": "request", "data": "data.frame(y = c(1, 2, 4, 8), s = factor(c('p', 'p', 'q', 'q')))",
     "req": req("cond", {"outcome": "y", "strata": "s"}, {"method": "b"})},
    {"name": "cond_strata_skipped", "kind": "request",
     "data": "data.frame(y = c(1, 2, 4, 8), s = factor(c('p', 'p', 'q', 'q')))",
     "req": req("cond", {"outcome": "y", "strata": "s"}, {"method": "b", "skip": "mad"})},
    {"name": "describe", "kind": "code", "code": "describe_runtime()$tools[['testkit.cond']][c('calls', 'conditions')]"},
    {"name": "register_bad_condition", "kind": "code",
     "code": "tryCatch({register_tool('testkit.bad', run_cond, calls = list('stats::var' = 'method ==')); 'registered'}, error = conditionMessage)"},
    {"name": "register_unnamed", "kind": "code",
     "code": "tryCatch({register_tool('testkit.bad2', run_cond, calls = list(NULL)); 'registered'}, error = conditionMessage)"},
    # events per parameter: 80 events, 20 non-events; 1 (group) + 1 (covariate) = 2 coefficients
    {"name": "epv_rarer", "kind": "request", "data": BIN_80_20,
     "req": req("epv", {"outcome": "y", "group": "g", "covariate": "x"})},
    {"name": "epv_flipped_level", "kind": "request", "data": BIN_80_20,
     "req": req("epv", {"outcome": "y", "group": "g", "covariate": "x"}, {"outcome_level": "no"})},
    {"name": "outcome_level_bad", "kind": "request", "data": BIN_80_20,
     "req": req("epv", {"outcome": "y", "group": "g", "covariate": "x"}, {"outcome_level": "maybe"})},
    {"name": "outcome_logical", "kind": "request",
     "data": "data.frame(y = c(TRUE, FALSE, TRUE, TRUE), g = factor(c('A', 'A', 'B', 'B')), x = 1:4)",
     "req": req("epv", {"outcome": "y", "group": "g", "covariate": "x"})},
    # outcome_both_levels (refuse, with redirect)
    {"name": "both_fail", "kind": "request", "data": BIN_GROUP_NO_EVENTS, "req": req("both", {"outcome": "y", "group": "g"})},
    {"name": "both_ok", "kind": "request", "data": BIN_BOTH_OK, "req": req("both", {"outcome": "y", "group": "g"})},
    # expected_counts (warn, with redirect)
    {"name": "assoc_sparse", "kind": "request", "data": ASSOC_SPARSE, "req": req("assoc", {"outcome": "y", "group": "g"})},
    {"name": "assoc_ok", "kind": "request", "data": ASSOC_OK, "req": req("assoc", {"outcome": "y", "group": "g"})},
    # positive + overdispersion
    {"name": "rate_quine", "kind": "request", "data": QUINE, "req": req("rate", {"outcome": "Days", "group": "Eth"})},
    {"name": "rate_even", "kind": "request", "data": COUNTS_EVEN,
     "req": req("rate", {"outcome": "y", "group": "g", "person_time": "pt"})},
    {"name": "rate_zero_pt", "kind": "request", "data": COUNTS_ZERO_PT,
     "req": req("rate", {"outcome": "y", "group": "g", "person_time": "pt"})},
    # sparse_strata
    {"name": "strat_sparse", "kind": "request", "data": STRAT_SPARSE,
     "req": req("strat", {"outcome": "y", "group": "g", "strata": "s"})},
    {"name": "strat_ok", "kind": "request", "data": STRAT_OK,
     "req": req("strat", {"outcome": "y", "group": "g", "strata": "s"})},
    # metadata min/max
    {"name": "meta", "kind": "code", "code": (
        "list(zero_one = column_metadata('a', c(0, 1, NA)), all_na = column_metadata('b', c(NA_real_, NA_real_)), "
        "inf = column_metadata('c', c(1, Inf)), int = column_metadata('d', c(3L, -2L)))")},
    # script_outcome_event reproduces outcome_event
    {"name": "script_event", "kind": "code", "code": (
        "local({ data <- data.frame(y = factor(c('a', 'b', 'b'), levels = c('a', 'b', 'c'))); "
        "ctx <- list(args = list(outcome_level = 'a')); "
        "lines <- script_outcome_event(ctx, 'y', var = 'ev'); "
        "env <- new.env(parent = baseenv()); env$data <- data; "
        "eval(parse(text = lines), envir = env); "
        "list(script = env$ev, runtime = outcome_event(data$y, 'a'), n_lines = length(lines)) })")},
]


@pytest.fixture(scope="module")
def r_results(tmp_path_factory) -> dict:
    home = tmp_path_factory.mktemp("catplat")
    cards_dir = write_cards(home / "cards", *CARDS)
    script = home / "driver.R"
    script.write_text(DRIVER, encoding="utf-8")
    proc = run_r(script, [str(RUNTIME_R_DIR), str(cards_dir), json.dumps(CASES)], home=home, timeout=300)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


def check(resp: dict, name: str) -> dict:
    found = [c for c in resp.get("checks") or [] if c["check"] == name]
    assert len(found) == 1, resp
    return found[0]


# ------------------------------------------------------- conditional calls


def test_conditional_call_applies_and_is_called(r_results):
    resp = r_results["cond_a"]
    assert resp["status"] == "ok", resp
    assert resp["implementation"]["calls"] == ["stats::var", "stats::median"]
    assert resp["implementation"]["not_applicable"] == ["stats::mad"]


def test_conditional_call_not_applicable_may_be_skipped(r_results):
    resp = r_results["cond_b"]
    assert resp["status"] == "ok", resp
    assert resp["implementation"] == {"calls": ["stats::var"], "verified": True,
                                      "not_applicable": ["stats::median", "stats::mad"]}


def test_applicable_conditional_call_skipped_is_mismatch(r_results):
    resp = r_results["cond_skip_required"]
    assert resp["status"] == "error" and resp["reason"] == "implementation_mismatch", resp
    assert "did not call stats::median" in resp["message"]
    assert resp["outputs"] == []


def test_condition_on_bound_role(r_results):
    assert r_results["cond_strata"]["status"] == "ok"
    assert r_results["cond_strata"]["implementation"]["calls"] == ["stats::var", "stats::mad"]
    skipped = r_results["cond_strata_skipped"]
    assert skipped["status"] == "error" and skipped["reason"] == "implementation_mismatch"
    assert "did not call stats::mad" in skipped["message"]


def test_describe_lists_conditions(r_results):
    d = r_results["describe"]
    assert d["calls"] == ["stats::var", "stats::median", "stats::mad"]
    assert d["conditions"] == {"stats::median": "method == 'a'", "stats::mad": "!is.null(strata)"}


def test_bad_registrations_fail(r_results):
    assert r_results["register_bad_condition"] != "registered"
    assert "named" in r_results["register_unnamed"]


# ------------------------------------------------- binary outcome, EPV, outcome_level


def test_events_per_parameter_uses_rarer_level(r_results):
    """80 events, 20 non-events, 2 coefficients: 20 / 2 = 10 passes min 10; counting events would give 40."""
    for name in ("epv_rarer", "epv_flipped_level"):
        resp = r_results[name]
        assert resp["status"] == "ok", resp
        c = check(resp, "events_per_parameter")
        assert c["detail"] == "20 events (rarer outcome level) / 2 coefficients", c
    assert r_results["epv_rarer"]["outputs"][0]["events"] == 80
    assert r_results["epv_flipped_level"]["outputs"][0]["events"] == 20


def test_invalid_outcome_level_refused_before_tool(r_results):
    resp = r_results["outcome_level_bad"]
    assert resp["status"] == "error" and resp["reason"] == "invalid_arguments", resp
    assert "'maybe'" in resp["message"] and "no, yes" in resp["message"]


def test_logical_outcome_coerced_to_0_1(r_results):
    resp = r_results["outcome_logical"]
    assert resp["status"] == "ok", resp
    assert resp["outputs"][0]["events"] == 3


# ------------------------------------------------------------------ checks


def test_outcome_both_levels_refuses_with_redirect(r_results):
    resp = r_results["both_fail"]
    assert resp["status"] == "refused" and resp["reason"] == "precondition_failed", resp
    assert resp["check"] == "outcome_both_levels" and resp["redirect"] == "testkit.exact"
    c = check(resp, "outcome_both_levels")
    assert c["status"] == "failed" and c["redirect"] == "testkit.exact"
    assert "A: 0 events, 3 non-events" in c["detail"]
    ok = check(r_results["both_ok"], "outcome_both_levels")
    assert ok["status"] == "passed" and "redirect" not in ok


def test_expected_counts_warns_with_redirect(r_results):
    resp = r_results["assoc_sparse"]
    assert resp["status"] == "ok"
    c = check(resp, "expected_counts")
    assert c["status"] == "failed" and c["redirect"] == "testkit.fisher"
    assert any("Fisher" in w for w in resp["warnings"])
    assert check(r_results["assoc_ok"], "expected_counts")["status"] == "passed"


def test_overdispersion_on_quine_redirects_to_negbin(r_results):
    resp = r_results["rate_quine"]
    assert resp["status"] == "ok", resp
    c = check(resp, "overdispersion")
    assert c["status"] == "failed" and c["redirect"] == "testkit.negbin", c
    assert check(resp, "positive")["status"] == "skipped"
    even = r_results["rate_even"]
    assert check(even, "overdispersion")["status"] == "passed"
    assert check(even, "positive")["status"] == "passed"


def test_positive_refuses_zero_person_time(r_results):
    resp = r_results["rate_zero_pt"]
    assert resp["status"] == "refused" and resp["check"] == "positive", resp
    assert "redirect" not in resp


def test_sparse_strata(r_results):
    c = check(r_results["strat_sparse"], "sparse_strata")
    assert c["status"] == "failed" and "s2" in c["detail"]
    assert check(r_results["strat_ok"], "sparse_strata")["status"] == "passed"


# ------------------------------------------------- metadata, scripts, server


def test_metadata_min_max(r_results):
    m = r_results["meta"]
    assert (m["zero_one"]["min"], m["zero_one"]["max"]) == (0, 1)
    assert (m["int"]["min"], m["int"]["max"]) == (-2, 3)
    for name in ("all_na", "inf"):
        assert "min" not in m[name] and "max" not in m[name]


def test_script_outcome_event_matches_runtime(r_results):
    s = r_results["script_event"]
    assert s["script"] == s["runtime"] == [True, False, False]
    assert s["n_lines"] > 1  # the helper is inlined


def test_signature_carries_min_max():
    sig = signature_from_metadata({"columns": [
        {"name": "y", "type": "numeric", "integer_valued": True, "min": 0, "max": 1},
        {"name": "z", "type": "numeric", "integer_valued": False}]})
    assert sig["columns"][0] == {"name": "y", "type": "numeric", "integer_valued": True, "min": 0, "max": 1}
    assert "min" not in sig["columns"][1]


def test_person_time_has_numeric_default():
    c = tcard("pt", ["outcome", "person_time"], types={"outcome": "count"})
    check_card(c)
    assert role_types(c, "person_time") == ["numeric"]


def test_categorical_type_names_load():
    for t in ("binary", "count", "ordinal"):
        check_card(tcard(f"t_{t}", ["outcome"], types={"outcome": t}))
    with pytest.raises(CardError):
        check_card(tcard("t_bad", ["outcome"], types={"outcome": "dichotomous"}))


META = {"id": "trial", "columns": [
    {"name": "arm", "type": "factor", "n_levels": 2, "levels": ["A", "B"]},
    {"name": "resp", "type": "factor", "n_levels": 2, "levels": ["no", "yes"]},
    {"name": "grade", "type": "factor", "n_levels": 3, "levels": ["low", "mid", "high"]},
    {"name": "resp01", "type": "numeric", "integer_valued": True, "min": 0, "max": 1},
    {"name": "score012", "type": "numeric", "integer_valued": True, "min": 0, "max": 2},
    {"name": "change", "type": "integer", "integer_valued": True, "min": -3, "max": 4},
    {"name": "cr", "type": "logical"},
]}


@pytest.mark.parametrize("outcome_type, column, ok", [
    ("binary", "resp", True), ("binary", "resp01", True), ("binary", "cr", True),
    ("binary", "grade", False), ("binary", "score012", False),
    ("count", "score012", True), ("count", "change", False), ("count", "resp", False),
    ("ordinal", "grade", True), ("ordinal", "resp", False),
])
def test_server_rejects_wrong_outcome_type_before_dispatch(outcome_type, column, ok):
    c = tcard("srv", ["outcome", "group"], types={"outcome": outcome_type})
    roles = {"outcome": column, "group": "arm"}
    if ok:
        assert validate_run(c, META, roles, None, "refuse")["outcome"] == [column]
    else:
        with pytest.raises(ValidationError) as e:
            validate_run(c, META, roles, None, "refuse")
        assert e.value.reason == "invalid_roles"
        assert f"'{column}'" in " ".join(e.value.messages)
