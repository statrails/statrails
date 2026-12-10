"""The multiple_imputation na_action (TK5 M1): apply_na_policy, run_mi, mi_pool,
the card's multiple_imputation block and the exported script.

Test tools registered by an R driver (as tests/test_composition.py does):

- testkit.mi_lm        lm(outcome ~ exposure [+ group] [+ covariate]); one row per
                       coefficient (no intercept). Opts in on outcome and covariate.
                       Every call's outputs are kept in MI_SEEN, so the tests can
                       pool them by hand.
- testkit.plain_lm     the same tool without the opt-in.
- testkit.mi_badconst  declares ybar (it varies across imputations) as constant.
- testkit.mi_untraced  declares stats::median, which it never calls.
- testkit.mi_requires  its block requires flag == 'ok'.

Each rule has a failing and a passing case, so disabling a guard fails a test.
"""

import asyncio
import json
import statistics
from pathlib import Path

import pytest

from statrails.paths import RUNTIME_R_DIR
from statrails.roletypes import CardError, check_card
from statrails.server.app import StatRailsServer
from statrails.server.registry import WorkerConn
from statrails.server.runs import build_audit_card
from statrails.server.validation import NA_ACTIONS, ValidationError, validate_run
from statrails.worker.client import Worker

from conftest import run_r
from test_categorical_platform import tcard
from test_export_scripts import run_script
from test_roletypes import write_cards

NA_MI = {"outcome": ["refuse", "complete_case", "multiple_imputation"],
         "exposure": ["refuse", "complete_case"], "group": ["refuse", "complete_case"],
         "covariate": ["refuse", "complete_case", "multiple_imputation"]}
NA_PLAIN = {"outcome": ["refuse", "complete_case"], "exposure": ["refuse", "complete_case"],
            "group": ["refuse", "complete_case"], "covariate": ["refuse", "complete_case"]}
TYPES = {"outcome": "numeric", "exposure": "factor"}
OUTPUTS = [{"name": n} for n in ("term", "estimate", "se", "df", "t", "p_value", "lcl", "ucl", "ybar", "n_obs")]
BLOCK = {"keys": ["term"], "estimate": "estimate", "se": "se", "constant": ["n_obs"], "dfcom": "df"}
FLAG = {"name": "flag", "type": "string", "default": "ok", "allowed": ["ok", "no"]}
CONF = {"name": "conf_level", "type": "numeric", "default": 0.95}


def lm_card(name, na_policy=NA_MI, block=BLOCK, arguments=(CONF,)):
    c = tcard(name, ["outcome", "exposure"], ["group", "covariate"], TYPES, arguments=list(arguments),
              na_policy=na_policy)
    c["outputs"] = OUTPUTS
    if block is not None:
        c["multiple_imputation"] = block
    return c


CARDS = [
    lm_card("mi_lm"),
    lm_card("plain_lm", na_policy=NA_PLAIN, block=None),
    lm_card("mi_badconst", block={**BLOCK, "constant": ["n_obs", "ybar"]}),
    lm_card("mi_untraced"),
    lm_card("mi_requires", block={**BLOCK, "requires": "flag == 'ok'"}, arguments=(CONF, FLAG)),
]

DRIVER = r"""
args <- commandArgs(trailingOnly = TRUE)
STATRAILS_RUNTIME_DIR <- args[1]
source(file.path(STATRAILS_RUNTIME_DIR, "run_tool.R"))
source(file.path(STATRAILS_RUNTIME_DIR, "canonical.R"))
cards_dir <- args[2]
cases <- jsonlite::fromJSON(args[3], simplifyVector = FALSE)

MI_SEEN <- list()
mi_lm_table <- function(data, roles, args) {
  rhs <- c(roles$exposure, roles$group, roles$covariate)
  f <- stats::as.formula(paste(bt(roles$outcome), "~", paste(bt(rhs), collapse = " + ")), env = globalenv())
  fit <- stats::lm(f, data = data)
  co <- summary(fit)$coefficients[-1, , drop = FALSE]
  ci <- stats::confint(fit, level = args$conf_level %||% 0.95)[-1, , drop = FALSE]
  data.frame(term = rownames(co), estimate = co[, 1], se = co[, 2], df = fit$df.residual, t = co[, 3],
             p_value = co[, 4], lcl = ci[, 1], ucl = ci[, 2], ybar = mean(data[[roles$outcome]]),
             n_obs = stats::nobs(fit), row.names = NULL, stringsAsFactors = FALSE)
}
mi_lm <- function(data, roles, args) {
  out <- mi_lm_table(data, roles, args)
  MI_SEEN[[length(MI_SEEN) + 1]] <<- out
  list(outputs = out, n_model = nrow(data))
}
script_mi_lm <- function(ctx) {
  list(helpers = c("bt", "mi_lm_table"),
       code = sprintf("result <- mi_lm_table(data, %s, %s)", script_lit(ctx$roles), script_lit(ctx$args)))
}
for (id in c("testkit.mi_lm", "testkit.plain_lm", "testkit.mi_badconst", "testkit.mi_requires")) {
  register_tool(id, mi_lm, calls = c("stats::lm", "stats::confint"), script = script_mi_lm)
}
register_tool("testkit.mi_untraced", mi_lm, calls = c("stats::lm", "stats::median"))

out <- list()
for (case in cases) {
  MI_SEEN <- list()
  res <- tryCatch({
    if (case$kind == "request") {
      data <- eval(parse(text = case$data), envir = globalenv())
      req <- case$req
      if (!is.null(req$dataset)) req$dataset$hash <- dataset_hash(as.data.frame(data))
      r <- run_request(req, data, cards_dir)
      r$loaded_namespaces <- NULL
      r$seen <- MI_SEEN
      r
    } else {
      eval(parse(text = case$code), envir = globalenv())
    }
  }, error = function(e) list(r_error = conditionMessage(e)))
  out[[case$name]] <- res
}
cat(to_json(out))
"""

# 40 rows: y has 6 NAs, x has 4 NAs (one row has both), arm is complete, site is
# complete, z is an auxiliary column. Deterministic (no RNG).
DATA = """local({
  i <- 1:40
  arm <- factor(ifelse(i %% 2 == 0, 'b', 'a'))
  x <- round(10 + 3 * sin(i), 3)
  y <- round(1 + 0.8 * (arm == 'b') + 0.4 * x + cos(3 * i), 3)
  z <- round(y + sin(7 * i), 3)
  site <- factor(ifelse(i <= 20, 's1', 's2'))
  y[c(3, 8, 15, 22, 29, 36)] <- NA
  x[c(5, 15, 27, 33)] <- NA
  data.frame(y = y, x = x, arm = arm, site = site, z = z, k = 5, kx = c(5, NA, rep(5, 38)))
})"""
# The same, with site missing in 3 rows that are complete otherwise.
DATA_SITE_NA = DATA.replace("y[c(3, 8", "site[c(2, 4, 6)] <- NA\n  y[c(3, 8")
# The same, with arm (exposure) missing in 2 rows.
DATA_ARM_NA = DATA.replace("y[c(3, 8", "arm[c(2, 4)] <- NA\n  y[c(3, 8")
# No missing values at all.
DATA_FULL = "local({ d <- " + DATA + "; d[stats::complete.cases(d[c('y', 'x')]), ] })"

ROLES = {"outcome": "y", "exposure": "arm", "covariate": ["x"]}
MI5 = {"m": 5}


def req(tool, roles=ROLES, args=None, na_action="refuse", na_options=None, dataset=None):
    r = {"tool_id": f"testkit.{tool}", "roles": roles, "args": args or {}, "na_action": na_action}
    if na_options is not None:
        r["na_options"] = na_options
    if dataset:
        r["dataset"] = dataset
    return r


CASES = [
    {"name": "refuse", "kind": "request", "data": DATA, "req": req("mi_lm")},
    {"name": "mi", "kind": "request", "data": DATA, "req": req("mi_lm", na_action="multiple_imputation", na_options=MI5)},
    {"name": "mi_again", "kind": "request", "data": DATA,
     "req": req("mi_lm", na_action="multiple_imputation", na_options=MI5)},
    {"name": "mi_default", "kind": "request", "data": DATA, "req": req("mi_lm", na_action="multiple_imputation")},
    {"name": "mi_other_seed", "kind": "request", "data": DATA,
     "req": req("mi_lm", na_action="multiple_imputation", na_options={"m": 5, "seed": 7})},
    {"name": "plain_mi", "kind": "request", "data": DATA, "req": req("plain_lm", na_action="multiple_imputation")},
    {"name": "plain_refuse", "kind": "request", "data": DATA, "req": req("plain_lm")},
    {"name": "plain_mi_full", "kind": "request", "data": DATA_FULL, "req": req("plain_lm", na_action="multiple_imputation")},
    {"name": "site_na", "kind": "request", "data": DATA_SITE_NA,
     "req": req("mi_lm", {**ROLES, "group": "site"}, na_action="multiple_imputation", na_options=MI5)},
    {"name": "arm_na", "kind": "request", "data": DATA_ARM_NA,
     "req": req("mi_lm", na_action="multiple_imputation", na_options=MI5)},
    {"name": "badconst", "kind": "request", "data": DATA,
     "req": req("mi_badconst", na_action="multiple_imputation", na_options=MI5)},
    {"name": "untraced", "kind": "request", "data": DATA,
     "req": req("mi_untraced", na_action="multiple_imputation", na_options=MI5)},
    {"name": "requires_no", "kind": "request", "data": DATA,
     "req": req("mi_requires", args={"flag": "no"}, na_action="multiple_imputation", na_options=MI5)},
    {"name": "requires_ok", "kind": "request", "data": DATA,
     "req": req("mi_requires", args={"flag": "ok"}, na_action="multiple_imputation", na_options=MI5)},
    # kx is constant (5) apart from one NA: mice logs it as constant and leaves the NA.
    {"name": "leftover", "kind": "request", "data": DATA,
     "req": req("mi_lm", {**ROLES, "covariate": ["x", "kx"]}, na_action="multiple_imputation", na_options=MI5)},
    {"name": "aux", "kind": "request", "data": DATA,
     "req": req("mi_lm", na_action="multiple_imputation", na_options={"m": 5, "auxiliary": ["z"]})},
    {"name": "aux_bound", "kind": "request", "data": DATA,
     "req": req("mi_lm", na_action="multiple_imputation", na_options={"m": 5, "auxiliary": ["x"]})},
    {"name": "aux_unknown", "kind": "request", "data": DATA,
     "req": req("mi_lm", na_action="multiple_imputation", na_options={"m": 5, "auxiliary": ["nope"]})},
    {"name": "options_without_mi", "kind": "request", "data": DATA,
     "req": req("mi_lm", na_action="complete_case", na_options=MI5)},
    {"name": "bad_m", "kind": "request", "data": DATA,
     "req": req("mi_lm", na_action="multiple_imputation", na_options={"m": 1})},
    {"name": "nothing_to_impute", "kind": "request", "data": DATA_FULL,
     "req": req("mi_lm", na_action="multiple_imputation", na_options=MI5)},
    {"name": "script", "kind": "request", "data": DATA,
     "req": req("mi_lm", na_action="multiple_imputation", na_options={"m": 5, "auxiliary": ["z"]},
                dataset={"id": "inline", "source": DATA, "derive": {}})},
    {"name": "maxit", "kind": "code",
     "code": "d <- " + DATA + "; m <- mi_impute(d[c('y', 'x', 'arm')], 5L, 20261210L); m$imp$iteration"},
]


@pytest.fixture(scope="module")
def cards_dir(tmp_path_factory) -> Path:
    return write_cards(tmp_path_factory.mktemp("cards"), *CARDS)


@pytest.fixture(scope="module")
def r_results(tmp_path_factory, cards_dir) -> dict:
    tmp = tmp_path_factory.mktemp("mi")
    script = tmp / "mi.R"
    script.write_text(DRIVER, encoding="utf-8")
    proc = run_r(script, [str(RUNTIME_R_DIR), str(cards_dir), json.dumps(CASES)], home=tmp, timeout=600)
    assert proc.returncode == 0, proc.stderr[-3000:]
    return json.loads(proc.stdout)


def rows(resp) -> dict:
    return {r["term"]: r for r in resp["outputs"]}


def rubin(Q, U, dfcom):
    """Rubin's rules with the Barnard-Rubin (1999) df, written out by hand."""
    m = len(Q)
    qbar = sum(Q) / m
    ubar = sum(U) / m
    b = statistics.variance(Q)
    t = ubar + (1 + 1 / m) * b
    lam = (1 + 1 / m) * b / t
    df_old = (m - 1) / lam ** 2
    df_obs = (dfcom + 1) / (dfcom + 3) * dfcom * (1 - lam)
    return qbar, t ** 0.5, df_old * df_obs / (df_old + df_obs)


# --------------------------------------------------------- needs_decision


def test_refuse_lists_multiple_imputation_and_names_every_action(r_results):
    resp = r_results["refuse"]
    assert resp["status"] == "needs_decision" and resp["reason"] == "missing_values"
    assert resp["allowed_na_actions"] == ["refuse", "complete_case", "multiple_imputation"]
    for action in resp["allowed_na_actions"][1:]:
        assert f"na_action = '{action}'" in resp["message"]


def test_card_without_opt_in_does_not_offer_multiple_imputation(r_results):
    resp = r_results["plain_refuse"]
    assert resp["status"] == "needs_decision"
    assert "multiple_imputation" not in resp["allowed_na_actions"]


def test_card_without_opt_in_refuses_multiple_imputation(r_results):
    resp = r_results["plain_mi"]
    assert resp["status"] == "refused" and resp["reason"] == "missing_values"
    assert "multiple_imputation" not in resp["allowed_na_actions"]


def test_card_without_opt_in_and_no_missing_values_is_an_argument_error(r_results):
    resp = r_results["plain_mi_full"]
    assert resp["status"] == "error" and resp["reason"] == "invalid_arguments"


# --------------------------------------------------------------- pooling


def test_pooled_rows_match_hand_coded_rubin_and_barnard_rubin(r_results):
    resp = r_results["mi"]
    assert resp["status"] == "ok", resp
    seen = resp["seen"]
    assert len(seen) == 5
    for term, row in rows(resp).items():
        per = [next(r for r in s if r["term"] == term) for s in seen]
        dfcom = sum(r["df"] for r in per) / len(per)
        qbar, se, df = rubin([r["estimate"] for r in per], [r["se"] ** 2 for r in per], dfcom)
        assert abs(row["estimate"] - qbar) <= 1e-10 * max(1, abs(qbar))
        assert abs(row["se"] - se) <= 1e-10 * max(1, se)
        assert abs(row["df"] - df) <= 1e-10 * max(1, df)


def test_t_and_interval_are_recomputed_from_the_pooled_values(r_results):
    for row in rows(r_results["mi"]).values():
        assert abs(row["t"] - row["estimate"] / row["se"]) <= 1e-12 * max(1, abs(row["t"]))
        assert row["lcl"] < row["estimate"] < row["ucl"]
        assert abs((row["ucl"] - row["estimate"]) - (row["estimate"] - row["lcl"])) <= 1e-9


def test_unpooled_columns_are_na_and_constants_kept(r_results):
    for row in rows(r_results["mi"]).values():
        assert row["ybar"] is None  # varies across imputations, not declared
        assert row["n_obs"] == 40


def test_same_seed_and_m_give_identical_outputs(r_results):
    assert r_results["mi"]["outputs"] == r_results["mi_again"]["outputs"]


def test_another_seed_gives_other_numbers(r_results):
    assert r_results["mi"]["outputs"] != r_results["mi_other_seed"]["outputs"]


def test_defaults_m_20_and_seed_reported(r_results):
    mi = r_results["mi_default"]["mi"]
    assert mi["m"] == 20 and mi["seed"] == 20261210
    assert len(r_results["mi_default"]["seen"]) == 20


def test_mi_block_reports_counts_maxit_fmi_and_riv(r_results):
    resp = r_results["mi"]
    mi = resp["mi"]
    assert mi["m"] == 5 and mi["seed"] == 20261210 and mi["auxiliary"] == []
    assert mi["n_imputed"] == {"y": 6, "x": 4}
    assert mi["maxit"] == r_results["maxit"] == 5
    assert len(mi["fmi"]) == len(mi["riv"]) == len(resp["outputs"])
    assert all(0 <= f <= 1 for f in mi["fmi"]) and all(r >= 0 for r in mi["riv"])


def test_rows_are_kept_and_n_model_check_holds(r_results):
    resp = r_results["mi"]
    assert resp["n_used"] == 40 and resp["n_dropped"] == 0


# ------------------------------------------------- roles that don't impute


def test_missing_values_in_a_role_without_the_opt_in_drop_rows(r_results):
    resp = r_results["site_na"]
    assert resp["status"] == "ok", resp
    assert resp["n_dropped"] == 3 and resp["n_used"] == 37


def test_exposure_is_not_imputed(r_results):
    resp = r_results["arm_na"]
    assert resp["status"] == "ok", resp
    assert "arm" not in resp["mi"]["n_imputed"]
    assert resp["n_dropped"] == 2


# ------------------------------------------------------------ guards


def test_constant_column_that_varies_is_an_error(r_results):
    resp = r_results["badconst"]
    assert resp["status"] == "error" and resp["reason"] == "mi_pooling_failed"
    assert "ybar" in resp["message"]


def test_implementation_lists_owner_and_mice_calls(r_results):
    calls = r_results["mi"]["implementation"]["calls"]
    assert calls == ["stats::lm", "stats::confint", "mice::mice", "mice::pool.scalar"]
    assert r_results["mi"]["implementation"]["verified"] is True


def test_untraced_declared_call_fails_the_run(r_results):
    resp = r_results["untraced"]
    assert resp["status"] == "error" and resp["reason"] == "implementation_mismatch"
    assert "stats::median" in resp["message"]


def test_requires_false_is_refused(r_results):
    resp = r_results["requires_no"]
    assert resp["status"] == "refused" and resp["reason"] == "mi_not_supported"
    assert "flag == 'ok'" in resp["message"]
    assert r_results["requires_ok"]["status"] == "ok"


def test_values_mice_leaves_missing_are_refused_with_logged_events(r_results):
    resp = r_results["leftover"]
    assert resp["status"] == "refused" and resp["reason"] == "imputation_incomplete"
    assert "kx" in resp["message"]
    assert any(e.get("out") == "kx" or "kx" in json.dumps(e) for e in resp["logged_events"])


# --------------------------------------------------------- na_options


def test_auxiliary_column_is_imputed_and_reported_not_bound(r_results):
    resp = r_results["aux"]
    assert resp["status"] == "ok", resp
    assert resp["mi"]["auxiliary"] == ["z"]
    assert resp["outputs"] != r_results["mi"]["outputs"]  # z changes the imputation model
    assert {r["term"] for r in resp["outputs"]} == {"armb", "x"}


@pytest.mark.parametrize("name, text", [
    ("aux_bound", "bound to a role"),
    ("aux_unknown", "not in the dataset"),
    ("options_without_mi", "apply only with na_action"),
    ("bad_m", "na_options.m"),
])
def test_bad_na_options_are_argument_errors(r_results, name, text):
    resp = r_results[name]
    assert resp["status"] == "error" and resp["reason"] == "invalid_arguments"
    assert text in resp["message"]


def test_nothing_to_impute_runs_once_with_a_warning(r_results):
    resp = r_results["nothing_to_impute"]
    assert resp["status"] == "ok"
    assert "mi" not in resp and len(resp["seen"]) == 1
    assert any("no missing values were left to impute" in w for w in resp["warnings"])
    assert "mice::mice" not in resp["implementation"]["calls"]


# ------------------------------------------------------------- script


def test_exported_script_reproduces_the_pooled_result(r_results, tmp_path):
    resp = r_results["script"]
    assert resp["status"] == "ok", resp
    script = resp["script"]
    assert "mice::mice" in script and "pool.scalar" in script and "seed = 20261210L" in script
    assert "mice = " in script.split("pins <- ", 1)[1].split("\n", 1)[0]
    path = tmp_path / "script.R"
    path.write_text(script, encoding="utf-8")
    proc = run_script(path, tmp_path / "result.json")
    assert proc.returncode == 0, proc.stderr[-2000:]
    got = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    for g, w in zip(got, resp["outputs"]):
        for k in ("estimate", "se", "df", "lcl", "ucl", "p_value"):
            assert abs(g[k] - w[k]) <= 1e-8 * max(1, abs(w[k])), (k, g[k], w[k])


# ------------------------------------------------------------- card checks


def test_card_check_accepts_the_block():
    check_card(lm_card("ok"))


@pytest.mark.parametrize("change, text", [
    (lambda c: c.pop("multiple_imputation"), "no multiple_imputation block"),
    (lambda c: c.update(na_policy=NA_PLAIN), "lists it for no role"),
    (lambda c: c["na_policy"].update(exposure=["refuse", "multiple_imputation"]), "outcome and covariate roles only"),
    (lambda c: c["multiple_imputation"].update(estimate="nope"), "not in outputs"),
    (lambda c: c["multiple_imputation"].pop("dfcom"), "needs keys, estimate, se and dfcom"),
])
def test_card_check_rejects_a_bad_block(change, text):
    c = lm_card("bad")
    c["na_policy"] = {k: list(v) for k, v in c["na_policy"].items()}
    c["multiple_imputation"] = dict(c["multiple_imputation"])
    change(c)
    with pytest.raises(CardError) as e:
        check_card(c)
    assert text in str(e.value)


def test_card_check_rejects_a_bad_timeout():
    c = lm_card("t")
    c["timeout_s"] = 0
    with pytest.raises(CardError) as e:
        check_card(c)
    assert "timeout_s" in str(e.value)
    c["timeout_s"] = 300
    check_card(c)


# ------------------------------------------------------- server and worker

META = {"id": "trial", "columns": [
    {"name": "y", "type": "numeric", "n_missing": 6}, {"name": "x", "type": "numeric", "n_missing": 4},
    {"name": "arm", "type": "factor", "levels": ["a", "b"]}, {"name": "z", "type": "numeric"},
]}


def test_server_knows_the_na_action():
    assert "multiple_imputation" in NA_ACTIONS
    assert validate_run(lm_card("v"), META, ROLES, None, "multiple_imputation",
                        na_options={"m": 5, "seed": 1, "auxiliary": ["z"]})["outcome"] == ["y"]


@pytest.mark.parametrize("na_action, na_options, text", [
    ("complete_case", {"m": 5}, "apply only with na_action"),
    ("multiple_imputation", {"n": 5}, "Unknown na_options: n"),
    ("multiple_imputation", {"m": 1}, "na_options.m"),
    ("multiple_imputation", {"m": True}, "na_options.m"),
    ("multiple_imputation", {"seed": 1.5}, "na_options.seed"),
    ("multiple_imputation", {"auxiliary": ["nope"]}, "not in dataset"),
    ("multiple_imputation", {"auxiliary": ["x"]}, "bound to a role"),
])
def test_server_rejects_bad_na_options_before_dispatch(na_action, na_options, text):
    with pytest.raises(ValidationError) as e:
        validate_run(lm_card("v"), META, ROLES, None, na_action, na_options=na_options)
    assert e.value.reason == "invalid_arguments" and text in " ".join(e.value.messages)


def stub_server(tmp_path, cards_dir, response):
    srv = StatRailsServer(token="t", cards_dir=cards_dir, log_path=tmp_path / "events.jsonl", runs_dir=tmp_path / "runs")
    sent = []

    async def no_send(message):
        raise AssertionError("dispatch is stubbed")

    srv.registry.add_worker(WorkerConn(name="stub", send=no_send, datasets={META["id"]: META}, cards={}))

    async def dispatch(conn, job, timeout):
        sent.append((job, timeout))
        return {"response": response}, None

    srv.registry.dispatch = dispatch
    return srv, sent


MI_BLOCK = {"m": 5, "seed": 20261210, "maxit": 5, "auxiliary": [], "n_imputed": {"y": 6}, "fmi": [0.1], "riv": [0.1]}


def test_server_sends_na_options_and_returns_the_mi_block(tmp_path, cards_dir):
    srv, sent = stub_server(tmp_path, cards_dir, {"status": "ok", "outputs": [], "n_used": 40, "n_dropped": 0,
                                                  "mi": MI_BLOCK})
    resp = asyncio.run(srv.run_tool("testkit.mi_lm", "trial", ROLES, None, "multiple_imputation",
                                    na_options={"m": 5}))
    assert resp["status"] == "ok", resp
    job, timeout = sent[0]
    assert job["na_action"] == "multiple_imputation" and job["na_options"] == {"m": 5}
    assert "timeout_s" not in job and timeout == srv.job_timeout
    assert resp["mi"] == MI_BLOCK and resp["na_options"] == {"m": 5}


def test_server_passes_logged_events_of_a_refusal(tmp_path, cards_dir):
    refusal = {"status": "refused", "reason": "imputation_incomplete", "message": "m",
               "logged_events": [{"it": 0, "im": 0, "dep": "", "meth": "constant", "out": "kx"}]}
    srv, _ = stub_server(tmp_path, cards_dir, refusal)
    resp = asyncio.run(srv.run_tool("testkit.mi_lm", "trial", ROLES, None, "multiple_imputation"))
    assert resp["reason"] == "imputation_incomplete" and resp["logged_events"][0]["out"] == "kx"


def test_card_timeout_raises_the_job_and_server_limits(tmp_path):
    slow = lm_card("slow")
    slow["timeout_s"] = 600
    cards = write_cards(tmp_path / "cards", slow)
    srv, sent = stub_server(tmp_path, cards, {"status": "ok", "outputs": [], "n_used": 40, "n_dropped": 0})
    asyncio.run(srv.run_tool("testkit.slow", "trial", ROLES, None, "refuse"))
    job, timeout = sent[0]
    assert job["timeout_s"] == 600 and timeout == 620


def test_audit_card_records_na_options_and_mi():
    card = lm_card("a")
    job = {"roles": ROLES, "args": {}, "na_action": "multiple_imputation", "na_options": {"m": 5}}
    audit = build_audit_card(run_id="r1", card=card, card_sha256=None, dataset_meta=META, job=job, worker="w",
                             runtime={}, response={"status": "ok", "outputs": [], "mi": MI_BLOCK}, timings={})
    assert audit["request"]["na_options"] == {"m": 5}
    assert audit["result"]["mi"] == MI_BLOCK


def test_worker_passes_na_options_and_uses_the_job_timeout(tmp_path, cards_dir):
    seen = {}

    class FakeRuntime:
        async def run(self, request, timeout):
            seen["request"], seen["timeout"] = request, timeout
            return {"status": "ok"}

        def describe(self):
            return {}

    class FakeDataset:
        data_path = tmp_path / "d.parquet"

        def job_dataset(self):
            return {"id": "trial"}

    w = Worker(server_url="ws://x", token="t", name="w", datasets={"trial": FakeDataset()}, cards_dir=cards_dir,
               job_timeout=100.0, runtimes={"r": FakeRuntime()})
    job = {"tool_id": "testkit.mi_lm", "card_version": "0.1.0", "dataset_id": "trial", "roles": ROLES,
           "args": {}, "na_action": "multiple_imputation", "na_options": {"m": 5}, "timeout_s": 600}
    asyncio.run(w.run_job(job))
    assert seen["request"]["na_options"] == {"m": 5} and seen["timeout"] == 600
    asyncio.run(w.run_job({**job, "timeout_s": None, "na_options": None}))
    assert "na_options" not in seen["request"] and seen["timeout"] == 100.0
