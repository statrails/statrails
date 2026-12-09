"""Repeated-measures datasets on the server (platform A2; plan D4, D12).

A long `sleep` dataset (subject_id ID, visit group) is prepared through the
real prepare_dataset.R. The server gets its metadata through a stub worker
whose `send` fails the test if a job is ever dispatched. Plan verification
lines V9, V13, V18, V21.
"""

import asyncio
import shutil

import pytest

from statrails.paths import TOOLKITS_DIR
from statrails.search import filter_reasons, signature_from_metadata
from statrails.server.app import StatRailsServer
from statrails.server.registry import WorkerConn
from statrails.server.validation import ValidationError, validate_run
from statrails.worker.datasets import prepare_dataset

from test_roletypes import paired_card, write_cards

SLEEP_LONG = {"source": "datasets::sleep", "column_roles": {"subject_id": "ID", "visit": "group"}}
PAIRED_ROLES = {"outcome": "extra", "subject_id": "ID", "visit": "group"}


@pytest.fixture(scope="module")
def sleep_meta(tmp_path_factory) -> dict:
    return prepare_dataset("sleep_long", SLEEP_LONG, cache_dir=tmp_path_factory.mktemp("cache")).metadata


@pytest.fixture(scope="module")
def cards_dir(tmp_path_factory):
    root = tmp_path_factory.mktemp("cards")
    shutil.copytree(TOOLKITS_DIR / "survival", root / "survival")
    return write_cards(root, paired_card())


def server(tmp_path, meta: dict, cards_dir=TOOLKITS_DIR) -> StatRailsServer:
    srv = StatRailsServer(token="t", cards_dir=cards_dir, log_path=tmp_path / "events.jsonl", runs_dir=tmp_path / "runs")

    async def no_dispatch(message):
        raise AssertionError(f"a job was dispatched: {message}")

    srv.registry.add_worker(WorkerConn(name="stub", send=no_dispatch, datasets={meta["id"]: meta}, cards={}))
    return srv


def run_tool(srv, tool_id, meta, roles, args=None) -> dict:
    return asyncio.run(srv.run_tool(tool_id, meta["id"], roles, args, "refuse"))


# ------------------------------------------------------------- contracts (V13)


def test_metadata_marks_subject_and_visit(sleep_meta):
    roles = {c["name"]: c.get("role") for c in sleep_meta["columns"]}
    assert roles == {"extra": None, "group": "visit", "ID": "subject_id"}


@pytest.mark.parametrize("entry, text", [
    ({**SLEEP_LONG, "derive": {"group": "as.integer(group)"}}, "visit column 'group' must be a factor"),
    ({**SLEEP_LONG, "derive": {"group": "replace(group, 1, NA)"}}, "visit column 'group' has 1 missing"),
    ({**SLEEP_LONG, "derive": {"ID": "replace(ID, 1, NA)"}}, "subject_id column 'ID' has 1 missing"),
    ({**SLEEP_LONG, "derive": {"group": "factor(rep('1', 20))"}}, "duplicated (subject, visit)"),
    ({"source": "datasets::sleep", "column_roles": {"subject_id": "ID"}}, "without a visit column each subject has one row"),
])
def test_contract_failures_name_the_column(tmp_path, entry, text):
    with pytest.raises(RuntimeError) as e:
        prepare_dataset("bad", entry, cache_dir=tmp_path)
    assert text in str(e.value)


# ---------------------------------------------------------------- guard (V9)


def test_guard_refuses_without_dispatch(tmp_path, sleep_meta):
    srv = server(tmp_path, sleep_meta)
    resp = run_tool(srv, "survival.km_median", sleep_meta, {"time": "extra", "event": "extra"})
    assert resp["status"] == "error" and resp["reason"] == "repeated_measures", resp
    assert "'group' as its visit column" in resp["message"]
    # The shipped tools that take visit (no survival tool does, so all toolkits are searched).
    visit_tools = sorted(t for t, c in srv.cards.items() if "visit" in c["data_roles"]["required"] + c["data_roles"].get("optional", []))
    assert visit_tools and resp["alternatives"] == visit_tools
    assert "run_id" not in resp
    assert srv.events.path.read_text(encoding="utf-8").count('"dispatched": false') == 1


def test_guard_names_visit_tools(tmp_path, sleep_meta, cards_dir):
    srv = server(tmp_path, sleep_meta, cards_dir)
    resp = run_tool(srv, "survival.km_median", sleep_meta, {"time": "extra", "event": "extra"})
    assert resp["reason"] == "repeated_measures"
    assert resp["alternatives"] == ["testkit.paired"]
    assert "testkit.paired" in resp["message"]


def test_guard_comes_before_binding_errors(sleep_meta):
    """Even an empty binding gets the guard's reason, which says what to do instead."""
    with pytest.raises(ValidationError) as e:
        validate_run(paired_card() | {"id": "testkit.x", "data_roles": {"required": ["outcome"], "types": {"outcome": "numeric"}}},
                     sleep_meta, {}, None, "refuse")
    assert e.value.reason == "repeated_measures"


def test_no_guard_without_visit_mark():
    meta = {"id": "wide", "columns": [{"name": "y", "type": "numeric"}, {"name": "g", "type": "factor", "levels": ["a", "b"]}]}
    card = paired_card() | {"data_roles": {"required": ["outcome", "group"], "types": {"outcome": "numeric"}}}
    assert validate_run(card, meta, {"outcome": "y", "group": "g"}, None, "refuse")


# --------------------------------------------------------------- search (V18)


def test_search_filters_non_visit_tools_with_reason(sleep_meta, cards_dir):
    from statrails.paths import load_cards

    cards = load_cards(cards_dir)
    reasons = filter_reasons(cards, signature_from_metadata(sleep_meta))
    survival = [t for t in cards if t.startswith("survival.")]
    assert set(reasons) == set(survival)
    assert all(r.startswith("repeated_measures:") for r in reasons.values())


def test_search_tools_lists_guarded_tools_under_filtered_out(tmp_path, sleep_meta, cards_dir):
    srv = server(tmp_path, sleep_meta, cards_dir)
    res = srv.search_tools("paired difference before and after", "sleep_long")
    assert [r["id"] for r in res["results"]] == ["testkit.paired"]
    assert res["results"][0]["eligible_columns"] == {"outcome": ["extra"], "subject_id": ["ID"], "visit": ["group"]}
    filtered = {f["id"]: f["reason"] for f in res["filtered_out"]}
    assert len(filtered) == 11 and all(r.startswith("repeated_measures:") for r in filtered.values())


# --------------------------------------------------------------- levels (V21)


@pytest.mark.parametrize("levels, text", [
    (["1", "9"], "'9' not a level of visit column 'group' (levels: 1, 2)"),
    (["2", "1"], "visit order"),
    (["1", "1"], "two different levels"),
])
def test_bad_levels_refused_without_dispatch(tmp_path, sleep_meta, cards_dir, levels, text):
    srv = server(tmp_path, sleep_meta, cards_dir)
    resp = run_tool(srv, "testkit.paired", sleep_meta, PAIRED_ROLES, {"levels": levels})
    assert resp["status"] == "error" and resp["reason"] == "invalid_arguments", resp
    assert text in resp["message"]
    assert "run_id" not in resp


def test_good_levels_pass_validation(sleep_meta):
    card = paired_card()
    assert validate_run(card, sleep_meta, PAIRED_ROLES, {"levels": ["1", "2"]}, "refuse")
    assert validate_run(card, sleep_meta, PAIRED_ROLES, None, "refuse")  # exactly two levels: default


def test_levels_required_when_visit_has_more_than_two(sleep_meta):
    meta = {**sleep_meta, "columns": [
        {**c, "levels": ["1", "2", "3"], "n_levels": 3} if c["name"] == "group" else c for c in sleep_meta["columns"]]}
    with pytest.raises(ValidationError) as e:
        validate_run(paired_card(), meta, PAIRED_ROLES, None, "refuse")
    assert e.value.reason == "invalid_arguments" and "'levels' is required" in e.value.messages[0]
