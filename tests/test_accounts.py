"""Account store, retention, purge and the admin CLI (plan Verification ›
Modes and startup, Retention and purge)."""

import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest

from statrails.cli import main
from statrails.server.accounts import AccountError, Accounts, sha256
from statrails.server.eventlog import MINIMAL_KEYS, EventLog
from statrails.server.runlock import ServerLock
from statrails.server.runs import RunStore

from public_helpers import ScriptedWorker, access_token_for, call, mcp_client, public_server

A, B = "alice@example.com", "bob@example.com"
KM = {"tool_id": "survival.km_median", "roles": {"time": "t", "event": "e"}}


# ------------------------------------------------------------------ store


def test_emails_lowercased_everywhere(tmp_path):
    acc = Accounts(tmp_path / "a.db")
    acc.invite("  Alice@Example.COM ")
    assert acc.user("ALICE@example.com")["email"] == A
    token = acc.issue_worker_token("ALICE@EXAMPLE.COM", "laptop")
    assert acc.worker_token_owner(token)[0] == A
    acc.disable("Alice@example.com")
    assert acc.user(A)["status"] == "disabled"


def test_secrets_stored_only_as_hashes(tmp_path):
    acc = Accounts(tmp_path / "a.db")
    acc.invite(A)
    worker = acc.issue_worker_token(A, "laptop")
    toks = acc.issue_tokens("client", A, [], "https://x/mcp")
    acc.put_auth_code("the-code", "client", A, {})
    acc.put_pending_login("the-state", "client", {})
    raw = (tmp_path / "a.db").read_bytes()
    for secret in (worker, toks["access_token"], toks["refresh_token"], "the-code", "the-state"):
        assert secret.encode() not in raw
    assert acc.worker_tokens()[0]["sha256"] == sha256(worker)


def test_sign_in_pins_google_sub(tmp_path):
    acc = Accounts(tmp_path / "a.db")
    acc.invite(A)
    assert acc.sign_in("Alice@example.com", "sub-1") == A
    assert acc.user(A)["status"] == "active" and acc.user(A)["google_sub"] == "sub-1"
    assert acc.sign_in(A, "sub-2") is None
    assert acc.sign_in(A, "sub-1") == A
    assert acc.sign_in("nobody@example.com", "sub-9") is None


def test_revoke_needs_unique_prefix(tmp_path):
    acc = Accounts(tmp_path / "a.db")
    acc.invite(A)
    token = acc.issue_worker_token(A, "laptop")
    with pytest.raises(AccountError):
        acc.revoke_worker_token("abc")  # too short
    acc.revoke_worker_token(sha256(token)[:10])
    assert acc.worker_token_owner(token) is None


def test_disabled_user_tokens_stop_working(tmp_path):
    acc = Accounts(tmp_path / "a.db")
    acc.invite(A)
    worker = acc.issue_worker_token(A, "laptop")
    toks = acc.issue_tokens("client", A, [], None)
    acc.disable(A)
    assert acc.worker_token_owner(worker) is None
    assert acc.access_token(toks["access_token"]) is None
    assert acc.refresh_token(toks["refresh_token"]) is None


# ------------------------------------------------------------- owner on runs


def _card(run_id: str, **extra) -> dict:
    return {"run_id": run_id, "created_at": datetime.now(timezone.utc).isoformat(), **extra}


def test_ownerless_card_loads_as_local_only(tmp_path):
    store = RunStore(tmp_path / "runs")
    store.write(_card("ev_0000000000000001"))  # a pre-public-server card: no owner field
    assert store.load("ev_0000000000000001") is not None
    assert store.load("ev_0000000000000001", "someone@else") is None


# ----------------------------------------------------------------- retention


def test_minimal_retention_keeps_only_allowlisted_keys(tmp_path):
    log = EventLog(tmp_path / "events.jsonl")
    log.append({"mcp_tool": "run_tool", "tool_id": "t", "status": "ok", "roles": {"time": "secret_col"},
                "future_key_added_by_tk3": "levels", "dataset_hash": "h", "timings": {"s": 1}}, A, "minimal")
    line = json.loads((tmp_path / "events.jsonl").read_text(encoding="utf-8"))
    assert set(line) <= MINIMAL_KEYS
    assert "future_key_added_by_tk3" not in line and "roles" not in line
    assert line["user"] == A and line["tool_id"] == "t"


def test_sweep_deletes_old_minimal_runs_only(tmp_path):
    store = RunStore(tmp_path / "runs")
    old = (datetime.now(timezone.utc) - timedelta(hours=25)).isoformat()
    new = datetime.now(timezone.utc).isoformat()
    store.write({"run_id": "ev_00000000000000a1", "created_at": old, "owner": A, "retention": "minimal"})
    store.write({"run_id": "ev_00000000000000a2", "created_at": new, "owner": A, "retention": "minimal"})
    store.write({"run_id": "ev_00000000000000b1", "created_at": old, "owner": B})
    assert store.sweep_minimal() == 1
    assert not (tmp_path / "runs" / "ev_00000000000000a1").exists()
    assert (tmp_path / "runs" / "ev_00000000000000a2").exists()
    assert (tmp_path / "runs" / "ev_00000000000000b1").exists()


def test_set_minimal_purges_earlier_data_of_caller_only(tmp_path):
    async def go():
        async with public_server(tmp_path) as (srv, base, _g):
            srv.accounts.invite(A)
            srv.accounts.invite(B)
            wa = await ScriptedWorker(base, srv.accounts.issue_worker_token(A, "a"), "wa", ["ds"]).start()
            wb = await ScriptedWorker(base, srv.accounts.issue_worker_token(B, "b"), "wb", ["ds"]).start()
            async with mcp_client(base, access_token_for(srv, A)) as ca, mcp_client(base, access_token_for(srv, B)) as cb:
                ra = await call(ca, "run_tool", dataset_id="ds", **KM)
                rb = await call(cb, "run_tool", dataset_id="ds", **KM)
                b_lines_before = [l for l in _lines(tmp_path) if l["user"] == B]
                out = await call(ca, "set_data_retention", mode="minimal")
            await wa.stop()
            await wb.stop()
            return ra, rb, b_lines_before, out

    ra, rb, b_before, out = asyncio.run(go())
    lines = _lines(tmp_path)
    a_lines = [l for l in lines if l["user"] == A]
    assert out["purged"]["runs_removed"] == 1 and out["purged"]["event_lines_removed"] == 1
    assert [l["mcp_tool"] for l in a_lines] == ["set_data_retention"]  # only the change event, written after
    assert set(a_lines[0]) <= MINIMAL_KEYS
    assert not (tmp_path / "runs" / ra["run_id"]).exists()
    assert (tmp_path / "runs" / rb["run_id"]).exists()
    assert [l for l in lines if l["user"] == B] == b_before


def _lines(tmp_path) -> list[dict]:
    return [json.loads(l) for l in (tmp_path / "events.jsonl").read_text(encoding="utf-8").splitlines()]


# ------------------------------------------------------------------ admin CLI


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("STATRAILS_HOME", str(tmp_path))
    return tmp_path


def _seed(home):
    log = EventLog(home / "logs" / "events.jsonl")
    for who in (A, B, A):
        log.append({"mcp_tool": "check_status", "status": "ok"}, who)
    runs = RunStore(home / "runs")
    runs.write(_card("ev_00000000000000a1", owner=A))
    runs.write(_card("ev_00000000000000b1", owner=B))
    return log


def test_admin_purge_with_server_stopped(home, capsys):
    log = _seed(home)
    b_before = [l for l in _read(log) if l["user"] == B]
    assert main(["admin", "purge", "ALICE@example.com"]) == 0
    lines = _read(log)
    assert not [l for l in lines if l["user"] == A]
    assert [l for l in lines if l["user"] == B] == b_before
    assert not (home / "runs" / "ev_00000000000000a1").exists()
    assert (home / "runs" / "ev_00000000000000b1").exists()


def test_admin_purge_refuses_while_server_runs(home, capsys):
    log = _seed(home)
    before = log.path.read_bytes()
    with ServerLock() as lock:
        assert lock.acquire()
        assert main(["admin", "purge", A]) != 0
    assert log.path.read_bytes() == before
    assert (home / "runs" / "ev_00000000000000a1").exists()


def _read(log) -> list[dict]:
    return [json.loads(l) for l in log.path.read_text(encoding="utf-8").splitlines()]


def test_admin_cli_accounts_and_tokens(home, capsys):
    assert main(["admin", "invite", "Carol@Example.com", "--retention", "minimal"]) == 0
    assert main(["admin", "worker-token", "issue", "carol@example.com", "--label", "laptop"]) == 0
    token = capsys.readouterr().out.strip().splitlines()[-1]
    acc = Accounts()
    assert acc.worker_token_owner(token)[0] == "carol@example.com"
    assert acc.user("carol@example.com")["retention"] == "minimal"
    assert main(["admin", "worker-token", "list"]) == 0
    assert token not in capsys.readouterr().out  # the list never shows the token itself
    assert main(["admin", "worker-token", "revoke", sha256(token)[:12]]) == 0
    assert acc.worker_token_owner(token) is None
    assert main(["admin", "disable", "CAROL@example.com"]) == 0
    assert main(["admin", "list"]) == 0
    assert "disabled" in capsys.readouterr().out
    assert main(["admin", "worker-token", "issue", "nobody@example.com", "--label", "x"]) == 1
