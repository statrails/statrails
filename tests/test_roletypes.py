"""Typed data roles (platform A1): predicates, card loading, binding checks.

Plan verification lines: V5, V6, V7, V8, V16, V17, V20 (card side).
"""

import copy
import json
from pathlib import Path

import pytest
import yaml

from statrails.paths import RUNTIME_R_DIR, TOOLKITS_DIR, load_cards
from statrails.roletypes import ROLE_TYPES, CardError, check_card, role_types
from statrails.server.validation import ValidationError, validate_run

from conftest import run_r

FIXTURE = Path(__file__).parent / "fixtures" / "role_types.json"
CARDS = load_cards(TOOLKITS_DIR)


def card(**data_roles) -> dict:
    """A minimal card using `outcome` (declared numeric) and `group`."""
    dr = {"required": ["outcome", "group"], "optional": [], "types": {"outcome": "numeric"}}
    dr.update(data_roles)
    return {"id": "testkit.two_group", "version": "0.1.0", "title": "t", "description": "d",
            "data_roles": dr, "arguments": [], "na_policy": {}, "preconditions": []}


def paired_card(**data_roles) -> dict:
    dr = {"required": ["outcome", "subject_id", "visit"], "optional": [], "types": {"outcome": "numeric"},
          "paired": True}
    dr.update(data_roles)
    c = card(**dr)
    c["id"] = "testkit.paired"
    c["na_policy"] = {"outcome": ["refuse", "complete_case"], "subject_id": ["refuse"], "visit": ["refuse"]}
    c["arguments"] = [{"name": "levels", "type": "string[]", "required": False, "doc": "two visit levels"}]
    return c


def write_cards(root: Path, *cards: dict) -> Path:
    for c in cards:
        toolkit, name = c["id"].split(".")
        (root / toolkit).mkdir(parents=True, exist_ok=True)
        (root / toolkit / f"{name}.yaml").write_text(yaml.safe_dump(c, sort_keys=False), encoding="utf-8")
    return root


def card_error(c: dict) -> str:
    with pytest.raises(CardError) as e:
        check_card(c)
    return str(e.value)


# ----------------------------------------------------------------- card load


def test_shipped_cards_load_and_keep_default_types():
    assert sum(t.startswith("survival.") for t in CARDS) == 11
    assert role_types(CARDS["survival.logrank"], "group") == ["factor"]
    assert role_types(CARDS["survival.logrank"], "strata") == ["factor", "integer_valued"]
    assert role_types(CARDS["survival.logrank"], "time") is None


def test_outcome_without_declared_type_fails_naming_role(tmp_path):
    """V5."""
    c = card()
    del c["data_roles"]["types"]
    assert "role 'outcome'" in card_error(c)
    with pytest.raises(CardError, match="role 'outcome'"):
        load_cards(write_cards(tmp_path, c))


def test_unknown_type_name_fails_naming_type(tmp_path):
    """V6."""
    c = card(types={"outcome": ["numeric", "continuous"]})
    assert "'continuous'" in card_error(c)
    with pytest.raises(CardError, match="'continuous'"):
        load_cards(write_cards(tmp_path, c))


def test_card_override_replaces_default():
    c = card(types={"outcome": "numeric", "group": ["factor", "integer_valued"]})
    check_card(c)
    assert role_types(c, "group") == ["factor", "integer_valued"]


@pytest.mark.parametrize("data_roles, match", [
    ({"types": {"outcome": "numeric", "strata": "factor"}}, "does not use"),
    ({"required": ["time", "outcome", "group"], "types": {"outcome": "numeric", "time": "numeric"}}, "column role"),
    ({"types": {"outcome": []}}, "empty"),
])
def test_bad_types_entries_fail(data_roles, match):
    assert match in card_error(card(**data_roles))


@pytest.mark.parametrize("change, missing", [
    (lambda c: c["data_roles"].update(required=["outcome", "visit"]), "subject_id"),
    (lambda c: c["data_roles"].update(required=["outcome", "subject_id"]), "visit"),
    (lambda c: c.update(arguments=[]), "'levels' argument"),
    # group became allowed on paired cards in TK4 (shift_table by arm); other analysis roles stay refused
    (lambda c: c["data_roles"].update(optional=["covariate"]), "covariate"),
])
def test_paired_card_needs_subject_visit_levels(change, missing):
    """V20: names the card and the missing piece."""
    c = paired_card()
    check_card(copy.deepcopy(c))
    change(c)
    msg = card_error(c)
    assert "testkit.paired" in msg and missing in msg


# ----------------------------------------------------------- predicate parity

PARITY_R = r"""
args <- commandArgs(trailingOnly = TRUE)
STATRAILS_RUNTIME_DIR <- args[1]
source(file.path(STATRAILS_RUNTIME_DIR, "common.R"))
source(file.path(STATRAILS_RUNTIME_DIR, "canonical.R"))
cases <- jsonlite::fromJSON(args[2], simplifyVector = FALSE)
out <- list()
for (case in cases) {
  # The vector a tool sees: the column as the R loader reads the prepared
  # data, or (data the contract refuses) the source vector itself.
  x <- if (!is.null(case$dir)) {
    read_contract(file.path(case$dir, "data.parquet"), file.path(case$dir, "contract.json"))$x
  } else {
    eval(parse(text = case$r), envir = baseenv())
  }
  out[[case$name]] <- lapply(ROLE_TYPES, function(f) isTRUE(f(x)))
}
cat(jsonlite::toJSON(out, auto_unbox = TRUE, null = "null"))
"""


@pytest.fixture(scope="module")
def parity(tmp_path_factory):
    """Each fixture column, as a one-column R source, through the engine
    (runtime/R/load_source.R -> statrails.data) to its metadata; and the R
    predicates on the vector the R loader reads back."""
    from concurrent.futures import ThreadPoolExecutor

    from statrails.data.contract import ContractError
    from statrails.data.engine import PrepareError, prepare
    from statrails.data.spec import parse_entry

    home = tmp_path_factory.mktemp("parity")

    def one(col):
        spec = parse_entry(col["name"], {"source": f"data.frame(x = {col['r']})"}, home)
        try:
            p = prepare(spec, home / "cache")
        except (PrepareError, ContractError) as e:
            return col["name"], None, str(e)
        return col["name"], p, None

    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(one, fixture_columns()))
    cases = [{"name": n, "r": c["r"], "dir": str(p.out_dir) if p else None}
             for (n, p, _), c in zip(results, fixture_columns())]
    (home / "cases.json").write_text(json.dumps(cases), encoding="utf-8")
    script = home / "parity.R"
    script.write_text(PARITY_R, encoding="utf-8")
    proc = run_r(script, [str(RUNTIME_R_DIR), str(home / "cases.json")], home=home, timeout=300)
    assert proc.returncode == 0, proc.stderr
    r = json.loads(proc.stdout)
    return {n: {"meta": p.metadata["columns"][0] if p else None, "refused": err, "r": r[n]} for n, p, err in results}


def fixture_columns():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))["columns"]


# The data contract refuses these source vectors (no NaN or +-Inf), so they
# never reach the server's metadata; R still checks them on the vector.
CONTRACT_REFUSED = {"with_inf"}


def test_fixture_covers_every_type():
    assert all(set(c["expect"]) == set(ROLE_TYPES) for c in fixture_columns())


@pytest.mark.parametrize("col", fixture_columns(), ids=lambda c: c["name"])
def test_r_and_python_predicates_agree(parity, col):
    """V7: R on the loaded vector, Python on the engine's metadata, both equal
    the fixture's expectation."""
    got = parity[col["name"]]
    assert set(got["r"]) == set(ROLE_TYPES)
    assert got["r"] == col["expect"], ("R", got["meta"])
    if col["name"] in CONTRACT_REFUSED:
        assert got["meta"] is None and "infinite" in got["refused"], got
        return
    assert got["refused"] is None, got["refused"]
    python = {t: ROLE_TYPES[t](got["meta"]) for t in ROLE_TYPES}
    assert python == col["expect"], ("Python", got["meta"])


# ------------------------------------------------------------ server binding

META = {
    "id": "trial",
    "columns": [
        {"name": "chg", "type": "numeric", "integer_valued": False},
        {"name": "arm", "type": "factor", "levels": ["A", "B"]},
        {"name": "sex", "type": "factor", "levels": ["F", "M"]},
        {"name": "age", "type": "numeric", "integer_valued": True},
    ],
}


def test_outcome_factor_refused_naming_column_and_type():
    """V8."""
    with pytest.raises(ValidationError) as e:
        validate_run(card(), META, {"outcome": "sex", "group": "arm"}, None, "refuse")
    msg = " ".join(e.value.messages)
    assert e.value.reason == "invalid_roles"
    assert "'sex'" in msg and "'outcome'" in msg and "a numeric column" in msg


def test_outcome_numeric_accepted():
    assert validate_run(card(), META, {"outcome": "chg", "group": "arm"}, None, "refuse") == {
        "outcome": ["chg"], "group": ["arm"]}


def test_same_column_two_roles_refused_by_server():
    """V16."""
    lung = {"id": "lung", "columns": [
        {"name": "time", "type": "numeric", "role": "time"},
        {"name": "event", "type": "integer", "role": "event"},
        {"name": "age", "type": "numeric", "integer_valued": True},
    ]}
    with pytest.raises(ValidationError) as e:
        validate_run(CARDS["survival.cox_hr_adjusted"], lung,
                     {"time": "time", "event": "event", "exposure": "age", "covariate": ["age"]}, None, "refuse")
    msg = " ".join(e.value.messages)
    assert e.value.reason == "invalid_roles"
    assert "Column 'age' is bound to more than one role (exposure, covariate)" in msg


# ------------------------------------------------------------------- R side

R_RUN = r"""
args <- commandArgs(trailingOnly = TRUE)
STATRAILS_RUNTIME_DIR <- args[1]
source(file.path(STATRAILS_RUNTIME_DIR, "run_tool.R"))
data <- as.data.frame(survival::lung)
data$event <- as.integer(data$status == 2)
data$sex <- factor(data$sex, 1:2, c("Male", "Female"))
data$sex_chr <- as.character(data$sex)
data$age_frac <- data$age + 0.5
cat(run_request_json(args[3], data, args[2]))
"""


def r_request(tmp_path, req: dict, cards_dir: Path = TOOLKITS_DIR) -> dict:
    script = tmp_path / "req.R"
    script.write_text(R_RUN, encoding="utf-8")
    proc = run_r(script, [str(RUNTIME_R_DIR), str(cards_dir), json.dumps(req)], home=tmp_path, timeout=120)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


TE = {"time": "time", "event": "event"}


def test_r_same_column_two_roles_refused(tmp_path):
    """V17."""
    resp = r_request(tmp_path, {"tool_id": "survival.cox_hr_adjusted", "args": {},
                                "roles": {**TE, "exposure": "age", "covariate": ["age"]}})
    assert resp["status"] == "error" and resp["reason"] == "invalid_roles"
    assert "'age'" in resp["message"] and "more than one role" in resp["message"]


@pytest.mark.parametrize("roles, role, column", [
    ({**TE, "group": "age"}, "group", "age"),                  # numeric group
    ({**TE, "group": "sex", "strata": "age_frac"}, "strata", "age_frac"),  # not integer-valued
])
def test_r_type_check_refuses(tmp_path, roles, role, column):
    resp = r_request(tmp_path, {"tool_id": "survival.logrank", "args": {}, "roles": roles})
    assert resp["status"] == "error" and resp["reason"] == "invalid_roles", resp
    assert f"Role '{role}'" in resp["message"] and f"'{column}'" in resp["message"]


def test_r_type_check_runs_after_coercion(tmp_path):
    """D3: a character group is coerced to a factor (with a warning), not refused."""
    resp = r_request(tmp_path, {"tool_id": "survival.logrank", "args": {}, "roles": {**TE, "group": "sex_chr"}})
    assert resp["status"] == "ok", resp
    assert any("sex_chr" in w and "converted" in w for w in resp["warnings"])


def test_r_outcome_type_refused_before_tool(tmp_path):
    """The R step checks a card's declared outcome type (the golden harness bypasses the server)."""
    cards = write_cards(tmp_path / "cards", card())
    resp = r_request(tmp_path, {"tool_id": "testkit.two_group", "args": {}, "roles": {"outcome": "sex", "group": "sex_chr"}},
                     cards)
    assert resp["status"] == "error" and resp["reason"] == "invalid_roles", resp
    assert "Role 'outcome' needs a numeric column; column 'sex' is factor" in resp["message"]


# ------------------------------------------------------- survival invariance


def test_survival_eval_eligible_sets_match_dev():
    """V14: per signature, the per-card filter keeps exactly the tools dev's role-set filter kept.

    tests/fixtures/survival_eligible_dev.json was written from origin/dev (75b04a8) before the change.
    """
    from statrails.search import eligible_tools

    ev = yaml.safe_load((TOOLKITS_DIR.parent / "evals" / "retrieval" / "survival.yaml").read_text(encoding="utf-8"))
    want = json.loads((Path(__file__).parent / "fixtures" / "survival_eligible_dev.json").read_text(encoding="utf-8"))
    survival = {t: c for t, c in CARDS.items() if t.startswith("survival.")}
    got = {name: sorted(eligible_tools(survival, sig)) for name, sig in ev["signatures"].items()}
    assert got == want
