"""Worker: dataset preparation, job execution, WebSocket hello/job/result."""

import asyncio
import json

import pytest
import websockets

from statrails.paths import TOOLKITS_DIR
from statrails.worker.client import Worker
from statrails.worker.datasets import prepare_dataset, load_config

from conftest import bump_card_version


def _job(**kw):
    job = {
        "type": "job",
        "job_id": "j1",
        "tool_id": "survival.km_median",
        "card_version": "0.1.0",
        "dataset_id": "lung",
        "roles": {"time": "time", "event": "event", "group": "sex"},
        "args": {},
        "na_action": "refuse",
    }
    job.update(kw)
    return job


def test_lung_metadata(prepared):
    meta = prepared["lung"].metadata
    cols = {c["name"]: c for c in meta["columns"]}
    assert meta["n_rows"] == 228
    assert cols["time"]["role"] == "time"
    assert cols["event"]["role"] == "event" and cols["event"]["type"] == "integer"
    assert cols["sex"]["type"] == "factor" and cols["sex"]["levels"] == ["Male", "Female"]
    assert cols["ph.ecog"]["type"] == "numeric" and cols["ph.ecog"]["integer_valued"]
    assert cols["ph.ecog"]["n_missing"] == 1
    assert meta["hash"].startswith("sha256v2:")


def test_mgus2_metadata(prepared):
    cols = {c["name"]: c for c in prepared["mgus2"].metadata["columns"]}
    assert cols["event_type"]["role"] == "event_type"
    assert cols["event_type"]["levels"] == ["censor", "pcm", "death"]
    assert cols["etime"]["role"] == "time"


def test_hash_is_stable_across_preparations(prepared, tmp_path):
    entry = load_config()["lung"]
    again = prepare_dataset("lung", entry, cache_dir=tmp_path, refresh=True)
    assert again.metadata["hash"] == prepared["lung"].metadata["hash"]


def test_run_job_ok(prepared):
    worker = Worker("ws://unused", "t", "test", prepared, TOOLKITS_DIR)
    result = asyncio.run(worker.run_job(_job()))
    resp = result["response"]
    assert result["type"] == "result" and result["job_id"] == "j1"
    assert resp["status"] == "ok"
    medians = {r["group"]: r["median"] for r in resp["outputs"]}
    assert medians == {"Male": 270, "Female": 426}
    assert resp["n_used"] == 228 and resp["n_dropped"] == 0
    assert resp["versions"]["packages"]["survival"]


def test_run_job_needs_decision(prepared):
    worker = Worker("ws://unused", "t", "test", prepared, TOOLKITS_DIR)
    job = _job(tool_id="survival.logrank", roles={"time": "time", "event": "event", "group": "sex", "strata": "ph.ecog"})
    resp = asyncio.run(worker.run_job(job))["response"]
    assert resp["status"] == "needs_decision"
    assert resp["n_missing"] == {"ph.ecog": 1}


def test_card_version_mismatch(prepared, cards_copy):
    bump_card_version(cards_copy)
    worker = Worker("ws://unused", "t", "test", prepared, cards_copy)
    resp = asyncio.run(worker.run_job(_job()))["response"]
    assert resp["status"] == "error"
    assert resp["reason"] == "card_version_mismatch"


def test_websocket_round_trip(prepared):
    """hello -> welcome -> job -> result against a stub server."""
    seen = {}

    async def scenario():
        done = asyncio.Event()

        async def handler(ws):
            seen["hello"] = json.loads(await ws.recv())
            await ws.send(json.dumps({"type": "welcome"}))
            await ws.send(json.dumps(_job()))
            seen["result"] = json.loads(await ws.recv())
            done.set()
            await ws.close()

        async with websockets.serve(handler, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            worker = Worker(f"ws://127.0.0.1:{port}", "tok", "test", prepared, TOOLKITS_DIR)
            task = asyncio.create_task(worker.serve_once())
            await asyncio.wait_for(done.wait(), 60)
            await asyncio.wait_for(task, 10)

    asyncio.run(scenario())
    hello = seen["hello"]
    assert hello["type"] == "hello" and hello["token"] == "tok"
    assert {d["id"] for d in hello["datasets"]} == set(load_config())
    assert hello["cards"]["survival.km_median"] == "0.1.0"
    assert seen["result"]["response"]["status"] == "ok"
    # Protocol 2: the hello carries each runtime's description.
    assert hello["protocol"] == 2
    r = hello["runtimes"]["r"]
    assert r["name"] == "r" and r["r_version"] == "4.5.1"
    assert set(r["isolation"]) >= {"collate", "tz", "threads", "profiles_skipped"}
    assert r["tools"]["survival.km_median"]["calls"] == ["survival::survfit"]


def test_wss_uses_certifi_not_os_store(monkeypatch, tmp_path):
    """A wss:// worker verifies against certifi (or $SSL_CERT_FILE), not the OS store."""
    import ssl

    import certifi

    from statrails.worker.client import tls_context

    seen = []
    real = ssl.create_default_context
    monkeypatch.setattr(ssl, "create_default_context", lambda **kw: seen.append(kw) or real(**kw))
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    assert tls_context("ws://127.0.0.1:8000/worker") is None
    assert isinstance(tls_context("wss://api.statrails.com/worker"), ssl.SSLContext)
    own = tmp_path / "company-ca.pem"
    own.write_bytes(open(certifi.where(), "rb").read())
    monkeypatch.setenv("SSL_CERT_FILE", str(own))
    tls_context("wss://api.statrails.com/worker")
    assert seen == [{"cafile": certifi.where()}, {"cafile": str(own)}]


# profile_dataset ---------------------------------------------------------------


def test_hello_names_the_profile_feature(prepared):
    hello = Worker("ws://unused", "t", "test", prepared, TOOLKITS_DIR).hello()
    assert hello["features"] == ["profile"] and hello["protocol"] == 2


def test_profile_message(prepared):
    """Answered without R; an unknown dataset is an error."""
    worker = Worker("ws://unused", "t", "test", prepared, TOOLKITS_DIR, runtimes={})
    ok = asyncio.run(worker.run_job({"type": "profile", "job_id": "p1", "dataset_id": "lung", "columns": ["sex"]}))
    assert ok["type"] == "result" and ok["job_id"] == "p1"
    assert [c["name"] for c in ok["response"]["columns"]] == ["sex"]
    assert ok["response"]["status"] == "ok" and ok["response"]["n_rows"] == 228
    missing = asyncio.run(worker.run_job({"type": "profile", "job_id": "p2", "dataset_id": "nope"}))["response"]
    assert missing["status"] == "error" and missing["reason"] == "unknown_dataset"


def test_profile_failure_sends_no_exception_text(prepared, monkeypatch):
    def boom(*a):
        raise ValueError("SECRET-001 is not a number")

    monkeypatch.setattr("statrails.worker.client.profile", boom)
    worker = Worker("ws://unused", "t", "test", prepared, TOOLKITS_DIR)
    resp = asyncio.run(worker.run_job({"type": "profile", "job_id": "p", "dataset_id": "lung"}))["response"]
    assert resp["reason"] == "profile_failed" and "ValueError" in resp["message"]
    assert "SECRET" not in json.dumps(resp)
