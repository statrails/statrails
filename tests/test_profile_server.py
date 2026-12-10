"""The profile_dataset MCP tool on the server (stub workers; no R)."""

import asyncio
import json

from statrails.server.registry import Limits

from public_helpers import ScriptedWorker, access_token_for, call, mcp_client, public_server

A, B = "alice@example.com", "bob@example.com"


def run(tmp_path, body, features=("profile",), hold=None, **server):
    """Alice and Bob each with a worker; `body(srv, alice_client, workers)`."""

    async def go():
        async with public_server(tmp_path, **server) as (srv, base, _g):
            workers = []
            for email, name, datasets in ((A, "wa", ["a_only", "shared"]), (B, "wb", ["b_secret", "shared"])):
                access_token_for(srv, email)
                workers.append(await ScriptedWorker(base, srv.accounts.issue_worker_token(email, "w"), name, datasets,
                                                    hold=hold, features=None if features is None else list(features)).start())
            try:
                async with mcp_client(base, access_token_for(srv, A)) as client:
                    return await body(srv, client, workers)
            finally:
                for w in workers:
                    await w.stop()

    return asyncio.run(go())


def events(tmp_path) -> list[dict]:
    lines = (tmp_path / "events.jsonl").read_text(encoding="utf-8").splitlines()
    return [e for e in map(json.loads, lines) if e["mcp_tool"] == "profile_dataset"]


def test_dispatches_to_own_worker_and_logs_no_body(tmp_path):
    async def body(srv, client, workers):
        out = await call(client, "profile_dataset", dataset_id="shared")
        await call(client, "profile_dataset", dataset_id="shared", columns=["t"])
        return out, workers

    out, (wa, wb) = run(tmp_path, body)
    assert out["status"] == "ok" and out["columns"] == [{"name": "wa"}]  # passed through
    assert [j["type"] for j in wa.jobs] == ["profile", "profile"] and not wb.jobs
    assert "columns" not in wa.jobs[0] and wa.jobs[1]["columns"] == ["t"]
    for event in events(tmp_path):
        assert set(event) == {"ts", "event_id", "user", "mcp_tool", "dataset_id", "status", "n_findings"}
        assert event["n_findings"] == 1


def test_foreign_dataset_is_unknown_and_not_dispatched(tmp_path):
    async def body(srv, client, workers):
        return [await call(client, "profile_dataset", dataset_id=ds) for ds in ("b_secret", "no_such_ds")], workers

    (foreign, missing), (wa, wb) = run(tmp_path, body)
    assert foreign["reason"] == missing["reason"] == "unknown_dataset"
    assert foreign["message"].replace("b_secret", "X") == missing["message"].replace("no_such_ds", "X")
    assert not wa.jobs and not wb.jobs
    assert {e["reason"] for e in events(tmp_path)} == {"unknown_dataset"}


def test_worker_without_the_feature_is_outdated_not_dispatched(tmp_path):
    async def body(srv, client, workers):
        return await call(client, "profile_dataset", dataset_id="shared"), workers

    out, (wa, _) = run(tmp_path, body, features=None)
    assert out["status"] == "error" and out["reason"] == "worker_outdated"
    assert not wa.jobs


def test_shares_the_concurrent_run_cap(tmp_path):
    hold = asyncio.Event()

    async def body(srv, client, workers):
        first = asyncio.create_task(call(client, "profile_dataset", dataset_id="shared"))
        while not workers[0].jobs:
            await asyncio.sleep(0.02)
        second = await call(client, "run_tool", tool_id="survival.km_median", dataset_id="shared",
                            roles={"time": "t", "event": "e"})
        hold.set()
        done = await first
        third = await call(client, "profile_dataset", dataset_id="shared")  # the slot was released
        return second, done, third

    second, done, third = run(tmp_path, body, hold=hold, limits=Limits(max_concurrent_runs=1))
    assert second["reason"] == "rate_limited"
    assert done["status"] == third["status"] == "ok"


def test_tool_is_listed_and_instructions_say_it_changes_nothing(tmp_path):
    async def body(srv, client, workers):
        return [t.name for t in (await client.list_tools()).tools], srv.mcp.instructions

    names, instructions = run(tmp_path, body)
    assert "profile_dataset" in names
    assert "nothing is applied by you or the tool" in instructions
