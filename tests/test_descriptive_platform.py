"""Platform deltas for the descriptive toolkit (TK4 M1).

- the multi-column analysis role `variable` (an endpoint role; cards declare its types)
- the `n_columns` check, also read by search eligibility and the endpoint filter
- na_action `available_case`
- paired cards with an optional `group`
- the optional `visit` role: unbound on a dataset that marks a visit column -> repeated_measures
- server: multi-column job roles, `subtool` passthrough, audit card subtools and citations

Every rule has a failing and a passing case. R-side cases run in one R process
(module fixture `r_results`), as in tests/test_categorical_platform.py.
"""

import asyncio
import json
from pathlib import Path

import pytest

from statrails.paths import RUNTIME_R_DIR
from statrails.roletypes import ENDPOINT_ROLES, MULTI_COLUMN_ROLES, CardError, check_card
from statrails.search import card_filter_reason, endpoint_filter_reason, signature_from_metadata
from statrails.server import app as app_module
from statrails.server.app import StatRailsServer
from statrails.server.registry import WorkerConn
from statrails.server.runs import build_audit_card
from statrails.server.validation import ValidationError, validate_run

from conftest import R_WRITE_PREPARED, run_r
from test_categorical_platform import tcard
from test_export_scripts import compare, copy_data, run_script
from test_roletypes import paired_card, write_cards

SUMM_NA = {"variable": ["refuse", "complete_case", "available_case"], "group": ["refuse", "complete_case"]}
N_COLUMNS_2 = {"check": "n_columns", "params": {"role": "variable", "min": 2}, "on_fail": "refuse",
               "message": "Needs at least two variables."}


def summ_card(name="summ", types="numeric", optional=("group",), preconditions=(), na_policy=None):
    return tcard(name, ["variable"], optional, {"variable": types}, na_policy=na_policy or SUMM_NA,
                 preconditions=preconditions)


def paired_group_card():
    c = paired_card(optional=["group"])
    c["id"] = "testkit.paired_group"
    c["na_policy"]["group"] = ["refuse", "complete_case"]
    return c


CARDS = [
    summ_card(),
    summ_card("cc", na_policy={"variable": ["refuse", "complete_case"], "group": ["refuse", "complete_case"]}),
    summ_card("pair", preconditions=[N_COLUMNS_2]),
    tcard("two_group", ["outcome", "group"], types={"outcome": "numeric"},
          na_policy={"outcome": ["refuse", "complete_case"], "group": ["refuse", "complete_case"]}),
    summ_card("visit_summ", optional=("group", "visit")),
    paired_group_card(),
]

DRIVER = R_WRITE_PREPARED + r"""
args <- commandArgs(trailingOnly = TRUE)
STATRAILS_RUNTIME_DIR <- args[1]
source(file.path(STATRAILS_RUNTIME_DIR, "run_tool.R"))
source(file.path(STATRAILS_RUNTIME_DIR, "canonical.R"))
cards_dir <- args[2]
cases <- jsonlite::fromJSON(args[3], simplifyVector = FALSE)
prepared_dir <- args[4]

# Per variable: n (non-missing), n_missing, mean of the non-missing values.
run_summ <- function(data, roles, args) {
  out <- do.call(rbind, lapply(roles$variable, function(v) {
    x <- data[[v]]
    data.frame(variable = v, n = sum(!is.na(x)), n_missing = sum(is.na(x)), mean = mean(x, na.rm = TRUE),
               var = stats::var(x, na.rm = TRUE))
  }))
  list(outputs = out, n_model = nrow(data))
}
script_summ <- function(ctx) {
  list(code = paste0(
    "result <- do.call(rbind, lapply(", script_lit(ctx$roles$variable), ", function(v) {\n",
    "  x <- data[[v]]\n",
    "  data.frame(variable = v, n = sum(!is.na(x)), n_missing = sum(is.na(x)), mean = mean(x, na.rm = TRUE),\n",
    "             var = stats::var(x, na.rm = TRUE))\n",
    "}))"))
}
for (id in c("summ", "cc", "pair", "visit_summ")) register_tool(paste0("testkit.", id), run_summ, calls = "stats::var", script = script_summ)
register_tool("testkit.two_group", function(data, roles, args) {
  list(outputs = data.frame(v = stats::var(data[[roles$outcome]])), n_model = nrow(data))
}, calls = "stats::var")

# Paired with group: per subject, the second minus the first visit, and the group.
run_pg <- function(data, roles, args) {
  d <- data[[args$levels[2]]] - data[[args$levels[1]]]
  out <- data.frame(subject = as.character(data[[roles$subject_id]]), group = as.character(data[[roles$group]]),
                    diff = d, v = stats::var(d), stringsAsFactors = FALSE)
  list(outputs = out, n_model = nrow(data))
}
script_pg <- function(ctx) {
  list(code = sprintf(paste0(
    "d <- data[[%s]] - data[[%s]]\n",
    "result <- data.frame(subject = as.character(data[[%s]]), group = as.character(data[[%s]]), diff = d, ",
    "v = stats::var(d), stringsAsFactors = FALSE)"),
    script_lit(ctx$args$levels[2]), script_lit(ctx$args$levels[1]), script_lit(ctx$roles$subject_id),
    script_lit(ctx$roles$group)))
}
register_tool("testkit.paired_group", run_pg, calls = "stats::var", script = script_pg)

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

# x has 3 NAs; y is complete; z is complete; g is a 2-level factor (with 2 NAs in G_NA).
X3NA = ("data.frame(x = c(1, NA, 3, NA, 5, 6, NA, 8, 9, 10), y = c(2, 4, 6, 8, 10, 12, 14, 16, 18, 20), "
        "z = 1:10 + 0.5, g = factor(rep(c('a', 'b'), 5)))")
G_NA = ("data.frame(x = c(1, NA, 3, NA, 5, 6, NA, 8, 9, 10), y = c(2, 4, 6, 8, 10, 12, 14, 16, 18, 20), "
        "g = factor(c('a', 'b', NA, 'b', 'a', NA, 'a', 'b', 'a', 'b')))")
# Long paired data: 4 subjects x 2 visits, group constant per subject (GROUP_OK) or not (GROUP_BAD).
PAIRED = ("data.frame(id = rep(c('s1', 's2', 's3', 's4'), 2), visit = factor(rep(c('v1', 'v2'), each = 4)), "
          "y = c(1, 2, 3, 4, 2, 4, 6, 9), arm = factor(rep(c('A', 'A', 'B', 'B'), 2)))")
PAIRED_BAD = PAIRED.replace("arm = factor(rep(c('A', 'A', 'B', 'B'), 2))", "arm = factor(c('A', 'A', 'B', 'B', 'A', 'B', 'B', 'B'))")
PG_ROLES = {"outcome": "y", "subject_id": "id", "visit": "visit", "group": "arm"}


def req(tool, roles, args=None, na_action="refuse", dataset=None):
    r = {"tool_id": f"testkit.{tool}", "roles": roles, "args": args or {}, "na_action": na_action}
    if dataset is not None:
        r["dataset"] = dataset
    return r


CASES = [
    # variable role: several columns
    {"name": "three_columns", "kind": "request", "data": X3NA,
     "req": req("summ", {"variable": ["x", "y", "z"], "group": "g"}, na_action="available_case")},
    {"name": "group_two_columns", "kind": "request", "data": X3NA,
     "req": req("summ", {"variable": "y", "group": ["g", "z"]})},
    # available_case
    {"name": "ac_keeps_variable_nas", "kind": "request", "data": X3NA,
     "req": req("summ", {"variable": ["x", "y"], "group": "g"}, na_action="available_case")},
    {"name": "ac_drops_group_nas", "kind": "request", "data": G_NA,
     "req": req("summ", {"variable": ["x", "y"], "group": "g"}, na_action="available_case")},
    {"name": "refuse_offers_ac", "kind": "request", "data": X3NA, "req": req("summ", {"variable": ["x", "y"]})},
    {"name": "refuse_without_ac", "kind": "request", "data": X3NA, "req": req("cc", {"variable": ["x", "y"]})},
    {"name": "ac_not_allowed", "kind": "request", "data": X3NA,
     "req": req("cc", {"variable": ["x", "y"]}, na_action="available_case")},
    {"name": "cc_drops_all", "kind": "request", "data": X3NA,
     "req": req("summ", {"variable": ["x", "y"]}, na_action="complete_case")},
    {"name": "ac_script", "kind": "request", "data": G_NA,
     "req": req("summ", {"variable": ["x", "y"], "group": "g"}, na_action="available_case",
                dataset={"id": "inline", "source": G_NA, "derive": {}})},
    # n_columns
    {"name": "n_columns_one", "kind": "request", "data": X3NA, "req": req("pair", {"variable": "y"})},
    {"name": "n_columns_two", "kind": "request", "data": X3NA, "req": req("pair", {"variable": ["y", "z"]})},
    # paired + group
    {"name": "paired_group", "kind": "request", "data": PAIRED, "req": req("paired_group", PG_ROLES)},
    {"name": "paired_group_differs", "kind": "request", "data": PAIRED_BAD, "req": req("paired_group", PG_ROLES)},
    {"name": "paired_group_script", "kind": "request", "data": PAIRED,
     "req": req("paired_group", PG_ROLES, dataset={"id": "inline", "source": PAIRED, "derive": {}})},
    {"name": "pair_rows_group", "kind": "code",
     "code": f"d <- {PAIRED}; pair_rows(d, 'id', 'visit', 'y', c('v1', 'v2'), group = 'arm')$data"},
    # R-side repeated-measures guard (the dataset marks a visit column)
    {"name": "visit_unbound", "kind": "request", "data": PAIRED,
     "req": req("visit_summ", {"variable": "y"}, dataset={"id": "long", "column_roles": {"visit": "visit", "subject_id": "id"}})},
    {"name": "visit_bound", "kind": "request", "data": PAIRED,
     "req": req("visit_summ", {"variable": "y", "visit": "visit"},
                dataset={"id": "long", "column_roles": {"visit": "visit", "subject_id": "id"}})},
    {"name": "no_visit_mark", "kind": "request", "data": PAIRED, "req": req("visit_summ", {"variable": "y"})},
]


@pytest.fixture(scope="module")
def cards_dir(tmp_path_factory):
    return write_cards(tmp_path_factory.mktemp("cards"), *CARDS)


@pytest.fixture(scope="module")
def r_results(tmp_path_factory, cards_dir) -> dict:
    tmp = tmp_path_factory.mktemp("desc")
    script = tmp / "desc.R"
    script.write_text(DRIVER, encoding="utf-8")
    proc = run_r(script, [str(RUNTIME_R_DIR), str(cards_dir), json.dumps(CASES), str(tmp / "prepared")], home=tmp, timeout=300)
    assert proc.returncode == 0, proc.stderr[-3000:]
    results = json.loads(proc.stdout)
    results["_prepared"] = str(tmp / "prepared")
    return results


def rows(resp) -> dict:
    return {r["variable"]: r for r in resp["outputs"]}


# ---------------------------------------------------------------- variable role


def test_variable_is_a_multi_column_endpoint_role():
    assert "variable" in MULTI_COLUMN_ROLES and "variable" in ENDPOINT_ROLES


def test_variable_has_no_default_type():
    c = summ_card()
    del c["data_roles"]["types"]["variable"]
    with pytest.raises(CardError, match="role 'variable'"):
        check_card(c)


def test_r_accepts_three_variable_columns(r_results):
    resp = r_results["three_columns"]
    assert resp["status"] == "ok", resp
    assert list(rows(resp)) == ["x", "y", "z"]


def test_r_refuses_two_group_columns(r_results):
    resp = r_results["group_two_columns"]
    assert resp["status"] == "error" and resp["reason"] == "invalid_roles", resp
    assert "'group' takes exactly one column" in resp["message"]


META = {"id": "trial", "columns": [
    {"name": "age", "type": "numeric", "integer_valued": True, "min": 14, "max": 45},
    {"name": "lwt", "type": "numeric", "integer_valued": True, "min": 80, "max": 250},
    {"name": "bwt", "type": "numeric", "integer_valued": True, "min": 709, "max": 4990},
    {"name": "race", "type": "factor", "levels": ["white", "black", "other"]},
    {"name": "smoke", "type": "factor", "levels": ["no", "yes"]},
]}


def test_server_accepts_three_variable_columns_and_refuses_two_groups():
    c = summ_card()
    assert validate_run(c, META, {"variable": ["age", "lwt", "bwt"], "group": "smoke"}, None, "refuse")["variable"] == [
        "age", "lwt", "bwt"]
    with pytest.raises(ValidationError) as e:
        validate_run(c, META, {"variable": "age", "group": ["smoke", "race"]}, None, "refuse")
    assert e.value.reason == "invalid_roles" and "'group' takes exactly one column" in " ".join(e.value.messages)


def test_server_rejects_factor_in_numeric_variable_before_dispatch():
    with pytest.raises(ValidationError) as e:
        validate_run(summ_card(), META, {"variable": ["age", "race"]}, None, "refuse")
    assert e.value.reason == "invalid_roles" and "'race'" in " ".join(e.value.messages)
    # A card that accepts both types takes the same binding.
    assert validate_run(summ_card(types=["numeric", "factor"]), META, {"variable": ["age", "race"]}, None, "refuse")


def stub_server(tmp_path, meta, cards_dir, response):
    srv = StatRailsServer(token="t", cards_dir=cards_dir, log_path=tmp_path / "events.jsonl", runs_dir=tmp_path / "runs")
    sent = []

    async def no_send(message):
        raise AssertionError("dispatch is stubbed")

    srv.registry.add_worker(WorkerConn(name="stub", send=no_send, datasets={meta["id"]: meta}, cards={}))

    async def dispatch(conn, job, timeout):
        sent.append(job)
        return {"response": response}, None

    srv.registry.dispatch = dispatch
    return srv, sent


def test_server_job_carries_every_variable_column(tmp_path, cards_dir):
    """The job sent to the worker keeps all 3 columns of a multi-column role."""
    srv, sent = stub_server(tmp_path, META, cards_dir, {"status": "ok", "outputs": [], "n_used": 189, "n_dropped": 0})
    resp = asyncio.run(srv.run_tool("testkit.summ", "trial", {"variable": ["age", "lwt", "bwt"], "group": "smoke"},
                                    None, "refuse"))
    assert resp["status"] == "ok", resp
    assert sent[0]["roles"] == {"variable": ["age", "lwt", "bwt"], "group": "smoke"}
    assert resp["roles"]["variable"] == ["age", "lwt", "bwt"]


def test_server_passes_subtool_through(tmp_path, cards_dir):
    refusal = {"status": "refused", "reason": "precondition_failed", "message": "m", "check": "min_n",
               "subtool": "testkit.two_group"}
    srv, _ = stub_server(tmp_path, META, cards_dir, refusal)
    resp = asyncio.run(srv.run_tool("testkit.summ", "trial", {"variable": "age"}, None, "refuse"))
    assert resp["subtool"] == "testkit.two_group" and resp["reason"] == "precondition_failed"


# ------------------------------------------------------------------- n_columns


def test_n_columns_refuses_one_column(r_results):
    resp = r_results["n_columns_one"]
    assert resp["status"] == "refused" and resp["reason"] == "precondition_failed", resp
    assert resp["check"] == "n_columns"
    ok = r_results["n_columns_two"]
    assert ok["status"] == "ok", ok
    assert ok["checks"][0]["check"] == "n_columns" and ok["checks"][0]["status"] == "passed"


def sig(*names):
    return signature_from_metadata({"columns": [c for c in META["columns"] if c["name"] in names]})


def test_search_eligibility_needs_n_columns_min_columns():
    pair = summ_card("pair", preconditions=[N_COLUMNS_2])
    assert card_filter_reason(pair, sig("age", "smoke")) is not None
    assert card_filter_reason(pair, sig("age", "lwt")) is None
    assert card_filter_reason(summ_card(), sig("age", "smoke")) is None


def test_endpoint_filter_lets_variable_take_several_columns():
    pair = summ_card("pair", preconditions=[N_COLUMNS_2])
    s = sig("age", "lwt", "smoke")
    assert endpoint_filter_reason(pair, s, ["age", "lwt"]) is None
    assert endpoint_filter_reason(summ_card(), s, ["age", "lwt"]) is None
    # A single-column endpoint role still takes one column.
    two = tcard("two_group", ["outcome", "group"], types={"outcome": "numeric"})
    assert endpoint_filter_reason(two, s, ["age", "lwt"]).startswith("endpoint:")
    # n_columns max caps the columns a multi-column endpoint role can take.
    capped = summ_card("one", preconditions=[{"check": "n_columns", "params": {"role": "variable", "max": 1},
                                             "on_fail": "refuse", "message": "One variable."}])
    assert endpoint_filter_reason(capped, s, ["age", "lwt"]).startswith("endpoint:")
    assert endpoint_filter_reason(capped, s, ["age"]) is None


# -------------------------------------------------------------- available_case


def test_available_case_keeps_variable_missing_values(r_results):
    resp = r_results["ac_keeps_variable_nas"]
    assert resp["status"] == "ok", resp
    assert rows(resp)["x"]["n_missing"] == 3 and rows(resp)["x"]["n"] == 7
    assert resp["n_dropped"] == 0 and resp["n_used"] == 10


def test_available_case_drops_rows_with_missing_group(r_results):
    resp = r_results["ac_drops_group_nas"]
    assert resp["status"] == "ok", resp
    assert resp["n_dropped"] == 2 and resp["n_used"] == 8


def test_complete_case_still_drops_every_incomplete_row(r_results):
    resp = r_results["cc_drops_all"]
    assert resp["status"] == "ok" and resp["n_dropped"] == 3 and rows(resp)["x"]["n_missing"] == 0


def test_needs_decision_offers_available_case_when_card_allows(r_results):
    resp = r_results["refuse_offers_ac"]
    assert resp["status"] == "needs_decision", resp
    assert resp["allowed_na_actions"] == ["refuse", "complete_case", "available_case"]
    assert "available_case" in resp["message"]
    other = r_results["refuse_without_ac"]
    assert other["allowed_na_actions"] == ["refuse", "complete_case"]
    assert "available_case" not in other["message"]


def test_available_case_refused_when_no_role_allows_it(r_results):
    resp = r_results["ac_not_allowed"]
    assert resp["status"] == "error" and resp["reason"] == "invalid_arguments", resp


def test_server_available_case_rules():
    assert validate_run(summ_card(), META, {"variable": "age"}, None, "available_case")
    cc = summ_card("cc", na_policy={"variable": ["refuse", "complete_case"]})
    with pytest.raises(ValidationError) as e:
        validate_run(cc, META, {"variable": "age"}, None, "available_case")
    assert e.value.reason == "invalid_arguments" and "available_case" in " ".join(e.value.messages)
    with pytest.raises(ValidationError):
        validate_run(summ_card(), META, {"variable": "age"}, None, "pairwise")


def test_available_case_script_reproduces_outputs(r_results, tmp_path):
    resp = r_results["ac_script"]
    assert resp["status"] == "ok", resp
    script = resp["script"]
    assert "na_action = available_case" in script
    path = tmp_path / "script.R"
    path.write_text(script, encoding="utf-8")
    copy_data(Path(r_results["_prepared"]) / "ac_script", tmp_path)
    proc = run_script(path, tmp_path / "result.json")
    assert proc.returncode == 0, proc.stderr[-2000:]
    assert not compare(json.loads((tmp_path / "result.json").read_text(encoding="utf-8")), resp["outputs"])


def test_docstring_and_instructions_name_available_case():
    assert "available_case" in app_module.INSTRUCTIONS
    import inspect

    src = inspect.getsource(StatRailsServer._register_tools) if hasattr(StatRailsServer, "_register_tools") else \
        inspect.getsource(app_module)
    assert 'or "available_case"' in src


# ------------------------------------------------------------- paired + group


def test_paired_card_may_take_group():
    check_card(paired_group_card())
    bad = paired_card(optional=["covariate"])
    with pytest.raises(CardError, match="outcome or group"):
        check_card(bad)


def test_pair_rows_carries_group(r_results):
    got = r_results["pair_rows_group"]
    assert [r["arm"] for r in got] == ["A", "A", "B", "B"]
    assert [r["id"] for r in got] == ["s1", "s2", "s3", "s4"]


def test_paired_group_run(r_results):
    resp = r_results["paired_group"]
    assert resp["status"] == "ok", resp
    assert [(r["subject"], r["group"], r["diff"]) for r in resp["outputs"]] == [
        ("s1", "A", 1), ("s2", "A", 2), ("s3", "B", 3), ("s4", "B", 5)]


def test_group_differing_between_visits_is_invalid_data(r_results):
    resp = r_results["paired_group_differs"]
    assert resp["status"] == "error" and resp["reason"] == "invalid_data", resp
    assert "s2" in resp["message"]


def test_paired_group_script_reproduces_outputs(r_results, tmp_path):
    resp = r_results["paired_group_script"]
    assert resp["status"] == "ok", resp
    path = tmp_path / "script.R"
    path.write_text(resp["script"], encoding="utf-8")
    copy_data(Path(r_results["_prepared"]) / "paired_group_script", tmp_path)
    proc = run_script(path, tmp_path / "result.json")
    assert proc.returncode == 0, proc.stderr[-2000:]
    assert not compare(json.loads((tmp_path / "result.json").read_text(encoding="utf-8")), resp["outputs"])


# ------------------------------------------------------------ optional visit


LONG = {"id": "long", "columns": [
    {"name": "id", "type": "factor", "role": "subject_id"},
    {"name": "visit", "type": "factor", "role": "visit", "levels": ["v1", "v2"]},
    {"name": "y", "type": "numeric", "integer_valued": False},
    {"name": "arm", "type": "factor", "levels": ["A", "B"]},
]}


def test_server_refuses_unbound_optional_visit():
    c = summ_card("visit_summ", optional=("group", "visit"))
    with pytest.raises(ValidationError) as e:
        validate_run(c, LONG, {"variable": "y", "group": "arm"}, None, "refuse", alternatives=["testkit.visit_summ"])
    assert e.value.reason == "repeated_measures"
    assert "visit" in " ".join(e.value.messages)
    assert validate_run(c, LONG, {"variable": "y", "group": "arm", "visit": "visit"}, None, "refuse")


def test_search_keeps_cards_with_optional_visit():
    s = signature_from_metadata(LONG)
    assert card_filter_reason(summ_card("visit_summ", optional=("group", "visit")), s) is None
    assert card_filter_reason(summ_card(), s).startswith("repeated_measures:")


def test_r_refuses_unbound_visit_on_a_visit_dataset(r_results):
    resp = r_results["visit_unbound"]
    assert resp["status"] == "error" and resp["reason"] == "repeated_measures", resp
    assert r_results["visit_bound"]["status"] == "ok", r_results["visit_bound"]
    assert r_results["no_visit_mark"]["status"] == "ok"


# --------------------------------------------------------------- audit card


def test_audit_card_records_subtools_and_their_citations():
    card = {"id": "testkit.comp", "version": "0.1.0"}
    runtime = {"tools": {
        "testkit.comp": {"calls": [], "citations": {}},
        "testkit.leaf": {"calls": ["stats::var"], "citations": {"stats": "R Core Team"}},
        "testkit.other": {"calls": ["smd::smd"], "citations": {"smd": "Saul B (2017)"}},
    }}
    response = {"status": "ok", "outputs": [], "implementation": {
        "calls": [], "verified": True,
        "subtools": [{"tool_id": "testkit.leaf", "card_version": "0.1.0", "calls": ["stats::var"], "n_calls": 3}]}}
    audit = build_audit_card(run_id="ev_0000000000000001", card=card, card_sha256=None, dataset_meta={"id": "d"},
                             job={"roles": {}, "args": {}, "na_action": "refuse"}, worker="w", runtime=runtime,
                             response=response, timings={})
    impl = audit["implementation"]
    assert impl["subtools"] == response["implementation"]["subtools"]
    assert impl["citations"] == {"stats": "R Core Team"}  # not smd: testkit.other did not run
    plain = build_audit_card(run_id="ev_0000000000000002", card={"id": "testkit.leaf", "version": "0.1.0"},
                             card_sha256=None, dataset_meta={"id": "d"}, job={}, worker="w", runtime=runtime,
                             response={"status": "ok", "implementation": {"calls": ["stats::var"], "verified": True}},
                             timings={})
    assert "subtools" not in plain["implementation"]
