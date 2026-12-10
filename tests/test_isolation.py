"""Per-user isolation, worker tokens and limits in public mode (plan
Verification › Isolation, Worker tokens, Limits)."""

import asyncio
import json

import pytest

from statrails.server.registry import HelloRefused, Limits, Registry, WorkerConn

from public_helpers import ScriptedWorker, access_token_for, call, mcp_client, public_server

A, B = "alice@example.com", "bob@example.com"
KM = {"tool_id": "survival.km_median", "roles": {"time": "t", "event": "e"}}


def run(coro):
    return asyncio.run(coro)


def worker_token(srv, email, label="w") -> str:
    if srv.accounts.user(email) is None:
        srv.accounts.invite(email)
    return srv.accounts.issue_worker_token(email, label)


async def _two_users(tmp_path, body, a_datasets=("a_only", "shared"), b_datasets=("b_secret", "shared"),
                     a_worker=True, b_worker=True):
    async with public_server(tmp_path) as (srv, base, _g):
        workers = []
        if a_worker:
            workers.append(await ScriptedWorker(base, worker_token(srv, A), "wa", list(a_datasets)).start())
        if b_worker:
            workers.append(await ScriptedWorker(base, worker_token(srv, B), "wb", list(b_datasets)).start())
        try:
            async with mcp_client(base, access_token_for(srv, A)) as ca, mcp_client(base, access_token_for(srv, B)) as cb:
                return await body(srv, ca, cb, workers)
        finally:
            for w in workers:
                await w.stop()


# ------------------------------------------------------------------ isolation


def test_check_status_lists_only_own_workers_and_datasets(tmp_path):
    async def body(srv, ca, cb, workers):
        return await call(ca, "check_status")

    st = run(_two_users(tmp_path, body))
    assert [w["name"] for w in st["workers"]] == ["wa"]
    assert sorted(d["id"] for d in st["datasets"]) == ["a_only", "shared"]
    assert "b_secret" not in json.dumps(st) and "wb" not in json.dumps(st)


def test_foreign_dataset_gets_same_error_as_nonexistent(tmp_path):
    async def body(srv, ca, cb, workers):
        out = {}
        for ds in ("b_secret", "no_such_ds"):
            out[ds] = [
                await call(ca, "describe_dataset", dataset_id=ds),
                await call(ca, "search_tools", query="median survival", dataset_id=ds),
                await call(ca, "run_tool", dataset_id=ds, **KM),
                await call(ca, "search_tools", query="median survival", dataset_id=ds, endpoint_columns=["t", "e"]),
            ]
        return out

    out = run(_two_users(tmp_path, body))
    for foreign, missing in zip(out["b_secret"], out["no_such_ds"]):
        assert foreign["status"] == missing["status"] == "error"
        assert foreign["reason"] == missing["reason"] == "unknown_dataset"
        assert foreign["message"].replace("b_secret", "X") == missing["message"].replace("no_such_ds", "X")


def test_no_error_message_names_other_users_datasets(tmp_path):
    async def body(srv, ca, cb, workers):
        replies = []
        for ds in ("b_secret", "nope"):
            replies.append(await call(ca, "describe_dataset", dataset_id=ds))
            replies.append(await call(ca, "search_tools", query="x", dataset_id=ds))
            replies.append(await call(ca, "run_tool", dataset_id=ds, **KM))
        replies.append(await call(ca, "export_run", run_id="ev_0000000000000000"))
        return replies

    replies = run(_two_users(tmp_path, body, b_datasets=("b_secret", "b_hidden", "shared")))
    for r in replies:
        assert r["status"] == "error"
        assert "b_hidden" not in json.dumps(r)  # never asked for by A, so never shown to A
    # The Available: list is A's own datasets only; "b_secret" appears only where A typed it.
    assert all("Available: a_only, shared." in r["message"] for r in replies[:6])
    assert "b_secret" not in json.dumps(replies[3:])


@pytest.mark.parametrize("b_has_worker", [False, True])
def test_no_worker_when_caller_has_none(tmp_path, b_has_worker):
    async def body(srv, ca, cb, workers):
        return [
            await call(ca, "describe_dataset", dataset_id="b_secret"),
            await call(ca, "search_tools", query="median", dataset_id="b_secret"),
            await call(ca, "run_tool", dataset_id="b_secret", **KM),
        ]

    for r in run(_two_users(tmp_path, body, a_worker=False, b_worker=b_has_worker)):
        assert r["status"] == "error" and r["reason"] == "no_worker"
        assert "b_secret" not in r["message"].split("Call check_status")[1]


def test_other_users_run_is_unknown(tmp_path):
    async def body(srv, ca, cb, workers):
        b_run = await call(cb, "run_tool", dataset_id="b_secret", **KM)
        return b_run, await call(ca, "export_run", run_id=b_run["run_id"]), await call(cb, "export_run", run_id=b_run["run_id"])

    b_run, a_export, b_export = run(_two_users(tmp_path, body))
    assert b_run["status"] == "ok"
    assert a_export["status"] == "error" and a_export["reason"] == "unknown_run"
    assert b_export["status"] == "ok" and b_export["audit"]["owner"] == B
    assert "paths" not in b_export  # no server paths in public mode


def test_same_dataset_id_dispatches_to_own_worker(tmp_path):
    async def body(srv, ca, cb, workers):
        ra = await call(ca, "run_tool", dataset_id="shared", **KM)
        rb = await call(cb, "run_tool", dataset_id="shared", **KM)
        return ra, rb, workers

    ra, rb, (wa, wb) = run(_two_users(tmp_path, body))
    assert ra["outputs"][0]["value"] == "wa" and rb["outputs"][0]["value"] == "wb"
    assert len(wa.jobs) == 1 and len(wb.jobs) == 1


def test_same_owner_duplicate_dataset_hello_refused(tmp_path):
    async def go():
        async with public_server(tmp_path) as (srv, base, _g):
            w1 = await ScriptedWorker(base, worker_token(srv, A, "one"), "w1", ["adtte"]).start()
            w2 = await ScriptedWorker(base, worker_token(srv, A, "two"), "w2", ["adtte", "other"]).start()
            await asyncio.wait_for(w2.task, 10)
            names = [w.name for w in srv.registry.workers_of(A)]
            await w1.stop()
            return w2, names

    w2, names = run(go())
    assert w2.reply["type"] == "error" and "adtte" in w2.reply["message"]
    assert w2.close_code == 1008
    assert names == ["w1"]


def test_result_for_job_not_dispatched_to_worker_is_ignored():
    async def go():
        reg = Registry()
        sent = []

        async def send(m):
            sent.append(m)

        a = WorkerConn("a", send, {"x": {}}, {}, owner=A)
        b = WorkerConn("b", send, {"y": {}}, {}, owner=B)
        reg.add_worker(a)
        reg.add_worker(b)
        task = asyncio.create_task(reg.dispatch(a, {"type": "job"}, timeout=0.5))
        await asyncio.sleep(0.05)
        job_id = sent[0]["job_id"]
        reg.resolve(b, {"type": "result", "job_id": job_id, "response": {"status": "ok", "forged": True}})
        with pytest.raises(asyncio.TimeoutError):
            await task
        return True

    assert run(go())


# --------------------------------------------------------------- worker tokens


def test_revoked_token_hello_closed_1008(tmp_path):
    async def go():
        async with public_server(tmp_path) as (srv, base, _g):
            token = worker_token(srv, A)
            srv.accounts.revoke_worker_token(srv.accounts.worker_tokens()[0]["sha256"][:12])
            w = await ScriptedWorker(base, token, "w", ["adtte"]).start()
            await asyncio.wait_for(w.task, 10)
            return w, srv.registry.workers_of(A)

    w, workers = run(go())
    assert w.reply["type"] == "error" and w.close_code == 1008 and workers == []


@pytest.mark.parametrize("how", ["revoke", "disable"])
def test_revocation_cuts_off_connected_worker_at_next_job(tmp_path, how):
    async def go():
        async with public_server(tmp_path) as (srv, base, _g):
            w = await ScriptedWorker(base, worker_token(srv, A), "w", ["adtte"]).start()
            async with mcp_client(base, access_token_for(srv, A)) as ca:
                ok = await call(ca, "run_tool", dataset_id="adtte", **KM)
                if how == "revoke":
                    srv.accounts.revoke_worker_token(srv.accounts.worker_tokens()[0]["sha256"][:12])
                    after = await call(ca, "run_tool", dataset_id="adtte", **KM)
                else:
                    # Disabling also kills A's MCP token, so call the server method directly,
                    # as a request already past the auth check would.
                    srv.accounts.disable(A)
                    after = await srv.run_tool("survival.km_median", "adtte", KM["roles"], None, None, owner=A)
            await asyncio.wait_for(w.task, 10)
            return ok, after, w

    ok, after, w = run(go())
    assert ok["status"] == "ok"
    assert after["status"] == "error" and after["reason"] == "worker_revoked"
    assert len(w.jobs) == 1  # the second job never reached the worker
    assert w.close_code == 1008


# ---------------------------------------------------------------------- limits


def test_third_concurrent_run_is_rate_limited(tmp_path):
    async def go():
        async with public_server(tmp_path) as (srv, base, _g):
            hold = asyncio.Event()
            w = await ScriptedWorker(base, worker_token(srv, A), "w", ["adtte"], hold=hold).start()
            async with mcp_client(base, access_token_for(srv, A)) as ca:
                first = [asyncio.create_task(call(ca, "run_tool", dataset_id="adtte", **KM)) for _ in range(2)]
                for _ in range(100):
                    if len(w.jobs) == 2:
                        break
                    await asyncio.sleep(0.02)
                third = await call(ca, "run_tool", dataset_id="adtte", **KM)
                hold.set()
                done = await asyncio.gather(*first)
            await w.stop()
            return third, done

    third, done = run(go())
    assert third["status"] == "error" and third["reason"] == "rate_limited"
    assert [d["status"] for d in done] == ["ok", "ok"]


def test_31st_run_in_a_minute_is_rate_limited(tmp_path):
    async def go():
        async with public_server(tmp_path) as (srv, base, _g):
            w = await ScriptedWorker(base, worker_token(srv, A), "w", ["adtte"]).start()
            async with mcp_client(base, access_token_for(srv, A)) as ca:
                results = [await call(ca, "run_tool", dataset_id="adtte", **KM) for _ in range(31)]
            await w.stop()
            return results

    results = run(go())
    assert all(r["status"] == "ok" for r in results[:30])
    assert results[30]["status"] == "error" and results[30]["reason"] == "rate_limited"


def test_fourth_worker_refused(tmp_path):
    async def go():
        async with public_server(tmp_path) as (srv, base, _g):
            ws = [await ScriptedWorker(base, worker_token(srv, A, f"t{i}"), f"w{i}", [f"d{i}"]).start() for i in range(4)]
            await asyncio.wait_for(ws[3].task, 10)
            n = len(srv.registry.workers_of(A))
            for w in ws:
                await w.stop()
            return ws[3], n

    fourth, n = run(go())
    assert fourth.reply["type"] == "error" and fourth.close_code == 1008 and n == 3


def test_more_than_50_datasets_refused():
    reg = Registry(limits=Limits(max_datasets=50))

    async def send(m):
        pass

    reg.add_worker(WorkerConn("w1", send, {f"a{i}": {} for i in range(30)}, {}, owner=A))
    with pytest.raises(HelloRefused, match="50"):
        reg.add_worker(WorkerConn("w2", send, {f"b{i}": {} for i in range(21)}, {}, owner=A))
    reg.add_worker(WorkerConn("w2", send, {f"b{i}": {} for i in range(20)}, {}, owner=A))  # exactly 50 is fine
    reg.add_worker(WorkerConn("w3", send, {f"c{i}": {} for i in range(50)}, {}, owner=B))  # B has its own cap
