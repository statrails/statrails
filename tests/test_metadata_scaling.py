"""Metadata scaling (Verification #8 label half, #30-#34).

Dataset metadata v2: column labels, n_levels and a 50-level display cap; a
catalog-only check_status; describe_dataset for columns; eligible_columns in
search_tools results.
"""

import asyncio
import json

import pytest

from statrails.search import signature_from_metadata
from statrails.server.app import StatRailsServer
from statrails.server.registry import WorkerConn
from statrails.server.validation import validate_run
from statrails.worker.datasets import prepare_dataset

from test_server_inprocess import call, stack

CREAT = "Créatinine (µmol/L)"
HGB = "Hémoglobine (g/dL) — « test »"


async def _send(message: dict) -> None:  # registered workers never get jobs here
    raise AssertionError("no job expected")


def server_with(tmp_path, datasets: list[dict]) -> StatRailsServer:
    srv = StatRailsServer(token="t", runs_dir=tmp_path / "runs")
    srv.registry.add_worker(WorkerConn("w", _send, {d["id"]: d for d in datasets}, {}))
    return srv


def synthetic(ds_id: str, n_columns: int, labels: dict[int, str] | None = None) -> dict:
    """Metadata for a dataset with a time and event column plus n_columns - 2 others."""
    labels = labels or {}
    cols = [{"name": "t", "type": "numeric", "role": "time", "label": "Time to event (days)", "n_missing": 0},
            {"name": "e", "type": "integer", "role": "event", "label": "Event indicator", "n_missing": 0}]
    for i in range(3, n_columns + 1):
        name = f"c{i:03d}"
        col = {"name": name, "type": "factor" if i % 3 == 0 else "numeric", "n_missing": 0,
               "label": labels.get(i, f"Laboratory measurement number {i} at the scheduled visit")}
        if col["type"] == "factor":
            col.update(n_levels=4, levels=["A", "B", "C", "D"])
        cols.append(col)
    return {"id": ds_id, "description": f"Synthetic dataset {ds_id} with {n_columns} columns.", "n_rows": 500,
            "hash": "sha256:" + "0" * 64, "columns": cols}


# ---------------------------------------------------------------- prepare_dataset


@pytest.fixture(scope="module")
def fixture_ds(tmp_path_factory):
    """mgus2 with a 200-level factor, a 50-level factor and two non-ASCII labels:
    one from the spec's labels map, one from a label attribute set by a derive."""
    cache = tmp_path_factory.mktemp("meta_cache")
    spec = {
        "source": "survival::mgus2",
        "derive": {
            "big": "factor(sprintf('L%03d', seq_along(id) %% 200))",
            "fifty": "factor(sprintf('L%02d', seq_along(id) %% 50))",
            "creat2": f"structure(creat, label = '{CREAT}')",
        },
        "labels": {"hgb": HGB},
    }
    plain = {**spec, "derive": {**spec["derive"], "creat2": "creat"}, "labels": {}}
    return prepare_dataset("fx", spec, cache_dir=cache), prepare_dataset("fx_plain", plain, cache_dir=cache)


def test_level_cap(fixture_ds):
    """#30: more than 50 levels -> n_levels + levels_truncated, no levels."""
    cols = {c["name"]: c for c in fixture_ds[0].metadata["columns"]}
    big, fifty = cols["big"], cols["fifty"]
    assert big["n_levels"] == 200 and big["levels_truncated"] is True and "levels" not in big
    assert fifty["n_levels"] == 50 and len(fifty["levels"]) == 50 and "levels_truncated" not in fifty
    assert cols["sex"]["n_levels"] == 2 and cols["sex"]["levels"] == ["F", "M"]


def test_level_cap_is_display_only(fixture_ds):
    """The cap never refuses a binding: the signature counts 200 levels, and a
    200-level group passes run_tool's validation."""
    meta = fixture_ds[0].metadata
    sig = {c["name"]: c for c in signature_from_metadata(meta)["columns"]}
    assert sig["big"]["levels"] == 200
    card = {"id": "x", "data_roles": {"required": ["time", "event", "group"], "optional": []}, "arguments": []}
    meta = {**meta, "columns": [{**c, "role": "time"} if c["name"] == "futime" else
                                {**c, "role": "event"} if c["name"] == "death" else c for c in meta["columns"]]}
    assert validate_run(card, meta, {"time": "futime", "event": "death", "group": "big"}, {}, None)


def test_labels_are_utf8_exact_and_do_not_change_the_hash(fixture_ds):
    """#8 (label half): labels survive prepare_dataset -> metadata.json byte for byte."""
    ds, plain = fixture_ds
    raw = json.loads((ds.data_path.parent / "metadata.json").read_bytes().decode("utf-8"))
    cols = {c["name"]: c for c in raw["columns"]}
    assert cols["creat2"]["label"].encode("utf-8") == CREAT.encode("utf-8")
    assert cols["hgb"]["label"].encode("utf-8") == HGB.encode("utf-8")
    assert cols["big"].get("label") is None  # derived, unlabelled
    assert cols["age"]["label"] == "AGE AT mgus_sp"  # a label attribute in survival::mgus2 itself
    assert ds.metadata["hash"] == plain.metadata["hash"]


def test_label_reaches_the_server_through_the_hello(fixture_ds, tmp_path):
    """#8: ... -> worker hello -> server (describe_dataset over MCP)."""
    async def go():
        async with stack(tmp_path, {"fx": fixture_ds[0]}) as (client, srv):
            return await call(client, "describe_dataset", dataset_id="fx", columns=["creat2", "hgb", "nope"])

    out = asyncio.run(go())
    assert [c["label"] for c in out["columns"]] == [CREAT, HGB]
    assert out["unknown"] == ["nope"]


def test_unknown_label_column_fails(tmp_path):
    with pytest.raises(RuntimeError, match="labels: no column named nope"):
        prepare_dataset("bad", {"source": "survival::lung", "labels": {"nope": "x"}}, cache_dir=tmp_path)


def test_shipped_datasets_have_labels(prepared):
    cols = {c["name"]: c for c in prepared["lung"].metadata["columns"]}
    assert cols["ph.ecog"]["label"].startswith("ECOG performance score")
    assert all(c.get("label") for c in prepared["mgus2"].metadata["columns"])


# ------------------------------------------------------------------- server tools


def test_check_status_is_a_small_catalog(tmp_path):
    """#31: 15 datasets x 150 columns -> under 8,000 characters, no column list."""
    srv = server_with(tmp_path, [synthetic(f"ds{i:02d}", 150) for i in range(15)])
    st = srv.check_status()
    text = json.dumps(st)
    assert len(text) < 8000, len(text)
    assert len(st["datasets"]) == 15
    for d in st["datasets"]:
        assert "columns" not in d
        assert d["n_columns"] == 150 and d["role_columns"] == {"time": "t", "event": "e"}
    assert "c003" not in text and "Laboratory" not in text


def test_describe_dataset_query_ranks_by_label(tmp_path):
    """#32."""
    labels = {7: "Analysis Visit", 20: "Baseline Value", 33: "Change from Baseline Value",
              58: "Analysis Value", 90: "Analysis Date", 111: "Parameter Value Unit"}
    srv = server_with(tmp_path, [synthetic("wide", 120, labels)])
    out = srv.describe_dataset("wide", query="analysis value")
    assert out["status"] == "ok"
    assert out["columns"][0]["name"] == "c058" and out["columns"][0]["label"] == "Analysis Value"
    assert len(out["columns"]) <= 20
    assert srv.describe_dataset("wide", query="zzz nothing")["columns"] == []


def test_describe_dataset_without_filter(tmp_path):
    """#33: > 50 columns -> role columns + a message naming query/columns;
    <= 50 columns -> every column."""
    srv = server_with(tmp_path, [synthetic("wide", 120), synthetic("narrow", 50)])
    wide = srv.describe_dataset("wide")
    assert [c["name"] for c in wide["columns"]] == ["t", "e"]
    assert "query" in wide["message"] and "columns" in wide["message"]
    narrow = srv.describe_dataset("narrow")
    assert len(narrow["columns"]) == 50 and "message" not in narrow
    assert srv.describe_dataset("nope")["reason"] == "unknown_dataset"


def test_search_tools_eligible_columns(tmp_path, prepared):
    """#34."""
    srv = server_with(tmp_path, [prepared["lung"].metadata])
    s = srv.search_tools("median overall survival by sex", "lung")
    km = next(r for r in s["results"] if r["id"] == "survival.km_median")
    assert km["eligible_columns"]["group"] == ["sex"]
    assert km["eligible_columns"]["time"] == ["time"]
    assert km["eligible_columns"]["event"] == ["event"]


def test_eligible_columns_are_capped(tmp_path):
    srv = server_with(tmp_path, [synthetic("wide", 150)])
    s = srv.search_tools("hazard ratio adjusted", "wide", k=11)
    cox = next(r for r in s["results"] if r["id"] == "survival.cox_hr_adjusted")
    assert len(cox["eligible_columns"]["covariate"]) == 20
    assert cox["n_eligible"]["covariate"] == 148  # every unmarked column; marked ones are not offered
    assert cox["eligible_columns"]["time"] == ["t"]
