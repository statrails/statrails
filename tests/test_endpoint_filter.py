"""Endpoint filter in search_tools (endpoint-filter plan, V1-V8, V12b, V15-V17).

The endpoint is the column(s) a question measures. A card passes the filter
iff it has no endpoint role, or the endpoint columns can be given distinct
endpoint roles of the card (search.endpoint_filter_reason). Server tests use a
stub worker with synthetic metadata, so no job is ever dispatched.
"""

import json
import subprocess
from pathlib import Path

import pytest
import yaml

from statrails.paths import REPO_ROOT, TOOLKITS_DIR, load_cards
from statrails.roletypes import MULTI_COLUMN_ROLES, endpoint_roles
from statrails.search import (
    BM25Search,
    card_filter_reason,
    endpoint_filter_reason,
    filter_reasons,
)
from statrails.server.app import SEARCH_FIELDS, StatRailsServer
from statrails.server.registry import WorkerConn
from statrails.worker.runtimes import r_runtime

CARDS = load_cards(TOOLKITS_DIR)
EVAL_DIR = REPO_ROOT / "evals" / "retrieval"
EVALS = {stem: yaml.safe_load((EVAL_DIR / f"{stem}.yaml").read_text(encoding="utf-8"))
         for stem in ("survival", "continuous", "categorical")}
LUNG_LIKE = EVALS["continuous"]["signatures"]["lung_like"]  # TIME/STATUS marked; AGE, SEX, WT_LOSS, ECOG
TRIAL_OS = EVALS["survival"]["signatures"]["trial_os"]      # OS_MONTHS/OS_EVENT marked; ARM, AGE, SEX, ...
FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "search_noendpoint_dev.json").read_text(encoding="utf-8"))


def of(prefix: str) -> dict[str, dict]:
    return {t: c for t, c in CARDS.items() if t.startswith(prefix)}


# ------------------------------------------------- no-endpoint path (V1a, V1b)


# Items moved out of those files after the recording (their fixture entries are skipped).
REMOVED_AFTER_FIXTURE = {"continuous/c030"}  # TK4 M5: moved to descriptive.yaml as d012


def fixture_cases():
    for key, want in FIXTURE["items"].items():
        if key in REMOVED_AFTER_FIXTURE:
            continue
        stem, item_id = key.split("/")
        item = next(it for it in EVALS[stem]["items"] if it["id"] == item_id)
        yield pytest.param(EVALS[stem]["signatures"][item["data"]], item["question"], want, id=key)


@pytest.mark.parametrize("sig, question, want", list(fixture_cases()))
def test_no_endpoint_search_matches_dev_fixture(sig, question, want):
    """V1a/V1b: without endpoint_columns, search and filter_reasons equal the pre-change fixture.

    Only the fixture's cards are indexed, so cards added later (e.g. TK3's) don't break it.
    """
    ids = {t for t, _ in want["results"]} | set(want["filter_reasons"])
    cards = {t: CARDS[t] for t in sorted(ids)}
    assert len(cards) == FIXTURE["_source"]["n_cards"]
    got = BM25Search(cards, FIXTURE["_source"]["fields"]).search(question, sig)
    assert [[t, s] for t, s in got] == want["results"]
    assert filter_reasons(cards, sig) == want["filter_reasons"]


FIXTURE_STEMS = ("survival", "continuous")  # the eval files that existed when the fixture was recorded


# Items added to those files after the fixture was recorded (named, so a dropped item still fails).
ADDED_AFTER_FIXTURE = {"continuous/c032", "continuous/c033", "continuous/c034"}  # TK4 M3b: ANOVA / Kruskal-Wallis


def test_fixture_covers_every_eval_item():
    """Every item of the fixture's eval files is in it (later files, e.g. categorical, postdate it)."""
    keys = {f"{stem}/{it['id']}" for stem in FIXTURE_STEMS for it in EVALS[stem]["items"]}
    assert ADDED_AFTER_FIXTURE <= keys
    assert not REMOVED_AFTER_FIXTURE & keys
    assert set(FIXTURE["items"]) - REMOVED_AFTER_FIXTURE == keys - ADDED_AFTER_FIXTURE


# ------------------------------------------------------------- the rule (V2-V8)


def test_time_event_endpoint_filters_every_continuous_card():
    """V2. Continuous cards that pass the data filter are listed with an endpoint reason;
    the rest keep their data reason (V8), but fail the endpoint rule too."""
    ep = ["OS_MONTHS", "OS_EVENT"]
    reasons = filter_reasons(CARDS, TRIAL_OS, ep)
    continuous = of("continuous.")
    assert set(continuous) <= set(reasons)
    data_ok = [t for t, c in continuous.items() if card_filter_reason(c, TRIAL_OS) is None]
    assert data_ok, "fixture should have continuous cards that pass the data filter"
    for t in data_ok:
        assert reasons[t].startswith("endpoint:"), (t, reasons[t])
    for t, c in continuous.items():
        assert endpoint_filter_reason(c, TRIAL_OS, ep) is not None, t


def test_age_endpoint_filters_every_survival_card():
    """V3: [AGE] on a lung-like signature filters survival cards; mean_difference is eligible."""
    reasons = filter_reasons(CARDS, LUNG_LIKE, ["AGE"])
    survival = of("survival.")
    assert set(survival) <= set(reasons)
    data_ok = [t for t, c in survival.items() if card_filter_reason(c, LUNG_LIKE) is None]
    assert data_ok
    for t in data_ok:
        assert reasons[t].startswith("endpoint:"), (t, reasons[t])
    for t, c in survival.items():
        assert endpoint_filter_reason(c, LUNG_LIKE, ["AGE"]) is not None, t
    assert "continuous.mean_difference" not in reasons


def test_reason_text():
    reason = endpoint_filter_reason(CARDS["survival.logrank"], LUNG_LIKE, ["AGE"])
    assert reason == "endpoint: AGE can't be this tool's time + event"


def test_event_column_alone_passes_event_cards():
    """V4: [OS_EVENT] passes every survival card that requires event."""
    for t, c in of("survival.").items():
        if "event" in c["data_roles"]["required"]:
            assert endpoint_filter_reason(c, TRIAL_OS, ["OS_EVENT"]) is None, t


def test_marked_column_never_fills_outcome():
    assert endpoint_filter_reason(CARDS["continuous.mean_difference"], TRIAL_OS, ["OS_EVENT"]) is not None
    assert endpoint_filter_reason(CARDS["continuous.mean_difference"], TRIAL_OS, ["OS_MONTHS"]) is not None


def test_event_column_fails_competing_risk_cards():
    """An `event` column can't be an `event_type`: the CR cards fail [time, event]."""
    for t in ("survival.cuminc_at_t", "survival.cs_hr_unadjusted", "survival.fine_gray_unadjusted"):
        assert endpoint_filter_reason(CARDS[t], TRIAL_OS, ["OS_MONTHS", "OS_EVENT"]) is not None, t


@pytest.mark.parametrize("sig", [LUNG_LIKE, TRIAL_OS], ids=["lung_like", "trial_os"])
def test_two_unmarked_columns_fail_single_endpoint_cards(sig):
    """V5: [AGE, SEX] can't fill a card with one single-column endpoint role.

    A multi-column endpoint role (`variable`, TK4) takes several columns, so
    a card whose `variable` accepts both types (standardized_mean_difference:
    "balance of age and sex") legitimately takes [AGE, SEX].
    """
    single = [t for t, c in CARDS.items()
              if len(endpoint_roles(c)) == 1 and endpoint_roles(c)[0] not in MULTI_COLUMN_ROLES]
    assert single
    for t in single:
        assert endpoint_filter_reason(CARDS[t], sig, ["AGE", "SEX"]) is not None, t
    assert endpoint_filter_reason(CARDS["descriptive.standardized_mean_difference"], sig, ["AGE", "SEX"]) is None


def test_card_without_endpoint_role_passes():
    """V7: the filter has no opinion on a card with no endpoint role."""
    card = {"id": "testkit.describe", "data_roles": {"required": ["group"], "optional": ["covariate"]}}
    assert endpoint_roles(card) == []
    assert endpoint_filter_reason(card, LUNG_LIKE, ["AGE"]) is None
    assert endpoint_filter_reason(card, LUNG_LIKE, ["TIME", "STATUS"]) is None


def test_data_reason_wins_when_both_filters_fail():
    """V8: paired_mean_difference fails the data filter (no subject_id/visit) and the endpoint filter."""
    card = CARDS["continuous.paired_mean_difference"]
    ep = ["OS_MONTHS", "OS_EVENT"]
    assert endpoint_filter_reason(card, TRIAL_OS, ep) is not None
    data = card_filter_reason(card, TRIAL_OS)
    assert data is not None
    assert filter_reasons(CARDS, TRIAL_OS, ep)["continuous.paired_mean_difference"] == data


def test_empty_endpoint_is_no_endpoint():
    assert filter_reasons(CARDS, LUNG_LIKE, []) == filter_reasons(CARDS, LUNG_LIKE)


# --------------------------------------------------- synthetic near-tie (V15)


def near_tie_cards() -> dict[str, dict]:
    """A survival card whose words match the question better than the continuous card's do,
    like c005 after TK3's cards shifted the BM25 weights (rmst 6.11 vs mean_difference 5.99)."""
    return {
        "survival.toy_rmst": {
            "id": "survival.toy_rmst", "title": "Restricted mean survival time difference",
            "aliases": ["average survival difference"],
            "description": "Average difference in time between the sexes or groups, with a 95% CI.",
            "data_roles": {"required": ["time", "event", "group"], "optional": []},
        },
        "continuous.toy_mean": {
            "id": "continuous.toy_mean", "title": "Mean difference",
            "aliases": ["t-test"],
            "description": "Difference in means of a numeric outcome between two groups.",
            "data_roles": {"required": ["outcome", "group"], "optional": [], "types": {"outcome": "numeric"}},
        },
    }


NEAR_TIE_Q = "What's the average difference in age between the sexes, with a 95% CI?"


def test_near_tie_reproduced_without_endpoint():
    """V15a: without endpoint_columns the survival card ranks first."""
    ranked = BM25Search(near_tie_cards(), SEARCH_FIELDS).search(NEAR_TIE_Q, LUNG_LIKE)
    assert [t for t, _ in ranked] == ["survival.toy_rmst", "continuous.toy_mean"]


def test_near_tie_fixed_with_endpoint():
    """V15b: with endpoint_columns=[AGE] the continuous card ranks first (the survival card is filtered)."""
    ranked = BM25Search(near_tie_cards(), SEARCH_FIELDS).search(NEAR_TIE_Q, LUNG_LIKE, ["AGE"])
    assert [t for t, _ in ranked] == ["continuous.toy_mean"]


# --------------------------------------------------- R <-> Python parity (V12b)


def r_verdicts(stem: str, tmp_path) -> set[tuple[str, str, str]]:
    spec = r_runtime().launch_spec(EVAL_DIR / "check_evals.R", [f"evals/retrieval/{stem}.yaml", "--verdicts"],
                                   home=tmp_path)
    proc = subprocess.run(spec.argv, env=spec.env, cwd=REPO_ROOT, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=300)
    assert proc.returncode == 0, proc.stderr
    return {tuple(line.split()) for line in proc.stdout.splitlines() if line.strip()}


@pytest.mark.parametrize("stem", ["survival", "continuous", "categorical"])
def test_r_verdicts_match_python(stem, tmp_path):
    ev = EVALS[stem]
    want = {
        (it["id"], t, "pass" if endpoint_filter_reason(c, ev["signatures"][it["data"]], it["endpoint"]) is None
         else "fail")
        for it in ev["items"] if it.get("endpoint")
        for t, c in CARDS.items()
    }
    assert {v for _, _, v in want} == {"pass", "fail"}
    assert r_verdicts(stem, tmp_path) == want


# ------------------------------------------------------- server (V1c-V17)


LUNG_META = {
    "id": "lung_like",
    "description": "Lung cancer cohort",
    "n_rows": 228,
    "columns": [
        {"name": "TIME", "type": "numeric", "role": "time"},
        {"name": "STATUS", "type": "numeric", "role": "event"},
        {"name": "AGE", "type": "numeric", "integer_valued": True},
        {"name": "SEX", "type": "factor", "levels": ["Male", "Female"]},
        {"name": "WT_LOSS", "type": "numeric", "integer_valued": True},
        {"name": "ECOG", "type": "factor", "levels": ["0", "1", "2", "3"]},
    ],
}


@pytest.fixture
def srv(tmp_path) -> StatRailsServer:
    s = StatRailsServer(token="t", log_path=tmp_path / "events.jsonl", runs_dir=tmp_path / "runs")

    async def no_dispatch(message):
        raise AssertionError(f"a job was dispatched: {message}")

    s.registry.add_worker(WorkerConn(name="stub", send=no_dispatch, datasets={"lung_like": LUNG_META}, cards={}))
    return s


def search_events(tmp_path) -> list[dict]:
    lines = (tmp_path / "events.jsonl").read_text(encoding="utf-8").splitlines()
    return [e for e in map(json.loads, lines) if e["mcp_tool"] == "search_tools"]


def test_server_without_endpoint_has_no_echo(srv):
    """V1c."""
    res = srv.search_tools("t-test on age by sex", "lung_like")
    assert res["status"] == "ok" and "endpoint_columns" not in res
    res = srv.search_tools("t-test on age by sex", "lung_like", endpoint_columns=[])
    assert res["status"] == "ok" and "endpoint_columns" not in res


def test_server_echoes_endpoint_and_filters(srv, tmp_path):
    """V1d, V3 through the server, V17."""
    res = srv.search_tools("t-test on age by sex", "lung_like", endpoint_columns=["AGE"])
    assert res["status"] == "ok"
    assert res["endpoint_columns"] == ["AGE"]
    assert res["results"][0]["id"] == "continuous.mean_difference"
    assert not any(r["id"].startswith("survival.") for r in res["results"])
    filtered = {f["id"]: f["reason"] for f in res["filtered_out"]}
    assert filtered["survival.logrank"] == "endpoint: AGE can't be this tool's time + event"
    assert search_events(tmp_path)[-1]["endpoint_columns"] == ["AGE"]


def test_server_no_survivor_next_steps(srv):
    # [AGE, SEX] now fits descriptive.standardized_mean_difference (TK4); no card takes AGE with STATUS
    res = srv.search_tools("anything", "lung_like", endpoint_columns=["AGE", "STATUS"])
    assert res["status"] == "ok" and res["results"] == []
    assert "without endpoint_columns" in res["next_steps"] and "describe_dataset" in res["next_steps"]


@pytest.mark.parametrize("endpoint, text", [
    (["AGE", "NOPE"], "not in dataset 'lung_like': NOPE"),                 # V6
    (["AGE", "AGE"], "AGE more than once"),                                # V16a
    (["AGE", "SEX", "ECOG", "WT_LOSS"], "names 4 columns; give at most 3"),  # V16b
    ("AGE", "must be a list of column names"),                             # V16c
    ([1], "must be a list of column names"),
])
def test_server_invalid_endpoint(srv, tmp_path, endpoint, text):
    res = srv.search_tools("t-test on age by sex", "lung_like", endpoint_columns=endpoint)
    assert res["status"] == "error" and res["reason"] == "invalid_arguments", res
    assert text in res["message"]
    assert "results" not in res
    ev = search_events(tmp_path)[-1]
    assert ev["status"] == "error" and ev["reason"] == "invalid_arguments" and ev["endpoint_columns"] == endpoint


def test_unknown_column_message_points_to_describe_dataset(srv):
    res = srv.search_tools("q", "lung_like", endpoint_columns=["NOPE"])
    assert "describe_dataset" in res["message"]


def test_event_log_without_endpoint(srv, tmp_path):
    """V17 (absent case): no endpoint_columns key when none was given."""
    srv.search_tools("t-test on age by sex", "lung_like")
    assert "endpoint_columns" not in search_events(tmp_path)[-1]
