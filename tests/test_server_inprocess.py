"""Server + worker + MCP client in one event loop (fast integration tests).

The cross-process end-to-end test is tests/test_e2e.py.
"""

import asyncio
import contextlib
import json
import socket
import time

import uvicorn
import websockets
from mcp import Client

from statrails.paths import TOOLKITS_DIR
from statrails.server.app import StatRailsServer
from statrails.worker.client import Worker
from statrails.worker.datasets import load_config

from conftest import bump_card_version

TOKEN = "test-token"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@contextlib.asynccontextmanager
async def stack(tmp_path, prepared=None, cards_dir=TOOLKITS_DIR, runtimes=None):
    """Start the server (and a worker if `prepared` is given); yield (client, server)."""
    port = free_port()
    srv = StatRailsServer(token=TOKEN, log_path=tmp_path / "events.jsonl", runs_dir=tmp_path / "runs")
    srv.test_port = port
    config = uvicorn.Config(srv.asgi_app(), host="127.0.0.1", port=port, log_level="warning")
    userver = uvicorn.Server(config)
    serve_task = asyncio.create_task(userver.serve())
    while not userver.started:
        await asyncio.sleep(0.05)
    worker_task = None
    if prepared is not None:
        worker = Worker(f"ws://127.0.0.1:{port}/worker", TOKEN, "test-worker", prepared, cards_dir, runtimes=runtimes)
        worker_task = asyncio.create_task(worker.serve_once())
        for _ in range(200):
            if srv.registry.workers:
                break
            await asyncio.sleep(0.05)
        assert srv.registry.workers, "worker did not connect"
    try:
        async with Client(f"http://127.0.0.1:{port}/mcp") as client:
            yield client, srv
    finally:
        if worker_task:
            worker_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await worker_task
        userver.should_exit = True
        await serve_task


async def call(client, tool, **arguments) -> dict:
    res = await client.call_tool(tool, arguments)
    assert not res.is_error, res.content
    return json.loads(res.content[0].text)


def events(tmp_path) -> list[dict]:
    path = tmp_path / "events.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


LUNG_SEX = {"time": "time", "event": "event", "group": "sex"}


# Verification #8 ----------------------------------------------------------------


def test_no_worker_fails_fast(tmp_path):
    async def go():
        async with stack(tmp_path) as (client, _):
            started = time.perf_counter()
            r = await call(client, "run_tool", tool_id="survival.km_median", dataset_id="lung", roles=LUNG_SEX)
            return r, time.perf_counter() - started

    r, seconds = asyncio.run(go())
    assert seconds < 5
    assert r["status"] == "error" and r["reason"] == "no_worker"
    assert "check_status" in r["message"] and "statrails worker connect" in r["message"]
    ev = [e for e in events(tmp_path) if e["mcp_tool"] == "run_tool"]
    assert len(ev) == 1 and ev[0]["status"] == "error" and not ev[0]["dispatched"]


# Main flow: status, search, run, log ------------------------------------------------------


def test_flow_with_worker(tmp_path, prepared):
    async def go():
        async with stack(tmp_path, prepared) as (client, srv):
            out = {}
            out["status"] = await call(client, "check_status")
            out["search"] = await call(client, "search_tools", query="median overall survival by sex", dataset_id="lung")
            out["km"] = await call(client, "run_tool", tool_id="survival.km_median", dataset_id="lung", roles=LUNG_SEX)
            strat = {**LUNG_SEX, "strata": "ph.ecog"}
            out["lr_refuse"] = await call(client, "run_tool", tool_id="survival.logrank", dataset_id="lung", roles=strat)
            out["lr_cc"] = await call(client, "run_tool", tool_id="survival.logrank", dataset_id="lung", roles=strat,
                                      na_action="complete_case")
            out["bad_group"] = await call(client, "run_tool", tool_id="survival.logrank", dataset_id="lung",
                                          roles={**LUNG_SEX, "group": "ph.ecog"})
            out["bad_event"] = await call(client, "run_tool", tool_id="survival.km_median", dataset_id="lung",
                                          roles={"time": "time", "event": "status"})
            return out

    out = asyncio.run(go())

    st = out["status"]
    assert [w["name"] for w in st["workers"]] == ["test-worker"]
    assert {d["id"] for d in st["datasets"]} == set(load_config())
    # v0.2: a catalog (no column lists); describe_dataset has the columns.
    lung = next(d for d in st["datasets"] if d["id"] == "lung")
    assert "columns" not in lung and lung["role_columns"] == {"time": "time", "event": "event"}
    assert lung["n_columns"] == 11

    # Verification #11, #12
    s = out["search"]
    assert s["results"][0]["id"] == "survival.km_median"
    cr = {"survival.cuminc_at_t", "survival.fine_gray_unadjusted", "survival.cs_hr_unadjusted"}
    assert cr.isdisjoint({r["id"] for r in s["results"]})
    assert {f["id"] for f in s["filtered_out"] if f["id"].startswith("survival.")} == cr
    assert all(f["reason"] for f in s["filtered_out"])

    km = out["km"]
    assert km["status"] == "ok"
    assert {r["group"]: r["median"] for r in km["outputs"]} == {"Male": 270, "Female": 426}
    assert km["interpretation_guide"] and km["pitfalls"] and km["provenance_id"]
    assert km["implementation"] == {"calls": ["survival::survfit"], "verified": True}

    # Verification #4, #5
    assert out["lr_refuse"]["status"] == "needs_decision"
    assert out["lr_refuse"]["n_missing"] == {"ph.ecog": 1}
    cc = out["lr_cc"]
    assert cc["status"] == "ok" and cc["n_dropped"] == 1
    assert abs(cc["outputs"][0]["statistic"] - 10.795060) < 1e-6

    # Verification #20, #9 (refused before dispatch)
    assert out["bad_group"]["status"] == "error" and "ph.ecog" in out["bad_group"]["message"]
    assert out["bad_event"]["status"] == "error" and "status" in out["bad_event"]["message"]

    # Verification #13a, #13b
    run_events = [e for e in events(tmp_path) if e["mcp_tool"] == "run_tool"]
    assert len(run_events) == 5
    for e in run_events:
        for key in ("tool_id", "roles", "args", "na_action", "status"):
            assert key in e
    dispatched = [e for e in run_events if e["dispatched"]]
    assert len(dispatched) == 3
    for e in dispatched:
        assert e["card_version"] == "0.1.0"
        assert e["dataset_hash"].startswith("sha256v2:")
        assert e["versions"]["R"] and e["versions"]["packages"]["survival"]
    not_dispatched = [e for e in run_events if not e["dispatched"]]
    assert {e["reason"] for e in not_dispatched} == {"invalid_roles"}
    assert {e["event_id"] for e in run_events} >= {out["km"]["provenance_id"]}


# Verification #10 -------------------------------------------------------------------


def test_card_version_mismatch(tmp_path, prepared, cards_copy):
    bump_card_version(cards_copy)

    async def go():
        async with stack(tmp_path, prepared, cards_dir=cards_copy) as (client, _):
            return await call(client, "run_tool", tool_id="survival.km_median", dataset_id="lung", roles=LUNG_SEX)

    r = asyncio.run(go())
    assert r["status"] == "error" and r["reason"] == "card_version_mismatch"


def test_protocol_1_worker_is_refused(tmp_path):
    """Verification #12: a protocol-1 hello is refused with a message naming protocol 2."""
    async def go():
        async with stack(tmp_path) as (_client, srv):
            port = srv.test_port
            async with websockets.connect(f"ws://127.0.0.1:{port}/worker") as ws:
                await ws.send(json.dumps({"type": "hello", "protocol": 1, "token": TOKEN, "worker": "old",
                                          "datasets": [], "cards": {}}))
                reply = json.loads(await ws.recv())
            return reply, dict(srv.registry.workers)

    reply, workers = asyncio.run(go())
    assert reply["type"] == "error"
    assert "protocol 2" in reply["message"]
    assert workers == {}
