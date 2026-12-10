"""Public mode sign-in (plan Verification › OAuth and accounts, Modes and startup).

Google is faked with an httpx MockTransport; no test talks to real Google.
"""

import asyncio
import json
import subprocess
import sys

import httpx
import pytest

from statrails.server.app import ConfigError, create_server

from public_helpers import access_token_for, call, mcp_client, oauth_flow, public_server


def run(coro):
    return asyncio.run(coro)


# ------------------------------------------------------------------ startup


PUBLIC_ENV = {"STATRAILS_AUTH": "google", "STATRAILS_PUBLIC_URL": "https://api.example.test",
              "GOOGLE_CLIENT_ID": "cid", "GOOGLE_CLIENT_SECRET": "csecret"}


@pytest.mark.parametrize("missing", ["STATRAILS_PUBLIC_URL", "GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET"])
def test_public_mode_refuses_to_start_without_settings(monkeypatch, tmp_path, missing):
    for k, v in PUBLIC_ENV.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv(missing)
    with pytest.raises(ConfigError, match=missing):
        create_server(log_path=tmp_path / "e.jsonl", runs_dir=tmp_path / "runs")


def test_public_mode_refuses_ws_trace(monkeypatch, tmp_path):
    for k, v in PUBLIC_ENV.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("STATRAILS_WS_TRACE", str(tmp_path / "trace.jsonl"))
    with pytest.raises(ConfigError, match="STATRAILS_WS_TRACE"):
        create_server(log_path=tmp_path / "e.jsonl", runs_dir=tmp_path / "runs")


@pytest.mark.parametrize("case", ["missing_secret", "ws_trace"])
def test_server_command_exits_non_zero(tmp_path, case):
    env = {**PUBLIC_ENV, "STATRAILS_HOME": str(tmp_path)}
    if case == "missing_secret":
        del env["GOOGLE_CLIENT_SECRET"]
    else:
        env["STATRAILS_WS_TRACE"] = str(tmp_path / "trace.jsonl")
    import os
    proc = subprocess.run([sys.executable, "-m", "statrails.cli", "server", "--port", "0"],
                          env={**os.environ, **env}, capture_output=True, text=True, timeout=60)
    assert proc.returncode != 0
    assert "Cannot start the server" in proc.stderr


def test_httpx_is_a_runtime_dependency():
    import tomllib
    from statrails.paths import REPO_ROOT

    deps = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["dependencies"]
    assert any(d.split(">")[0].split("=")[0].split("<")[0].strip() == "httpx" for d in deps)
    import httpx  # noqa: F401


# ------------------------------------------------------------------ OAuth


def test_mcp_without_token_is_401_with_resource_metadata(tmp_path):
    async def go():
        async with public_server(tmp_path) as (_srv, base, _g):
            async with httpx.AsyncClient() as http:
                r = await http.post(f"{base}/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
                                    headers={"Accept": "application/json, text/event-stream"})
                meta = await http.get(f"{base}/.well-known/oauth-protected-resource/mcp")
            return base, r, meta

    base, r, meta = run(go())
    assert r.status_code == 401
    assert "resource_metadata=" in r.headers["www-authenticate"]
    assert "/.well-known/oauth-protected-resource" in r.headers["www-authenticate"]
    assert meta.status_code == 200 and meta.json()["authorization_servers"][0].rstrip("/") == base


def test_full_flow_yields_token_for_invited_email(tmp_path):
    async def go():
        async with public_server(tmp_path) as (srv, base, google):
            srv.accounts.invite("alice@example.com")
            flow = await oauth_flow(base, google, "alice@example.com")
            async with mcp_client(base, flow["token"]["access_token"]) as client:
                status = await call(client, "check_status")
            loaded = await srv.oauth.load_access_token(flow["token"]["access_token"])
            return flow, status, loaded, google

    flow, status, loaded, google = run(go())
    assert flow["google_query"]["scope"] == "openid email"
    assert flow["google_query"]["code_challenge_method"] == "S256"
    assert google.requests[0]["code_verifier"]  # PKCE with Google too
    assert loaded.subject == "alice@example.com"
    assert status["account"]["email"] == "alice@example.com"
    assert status["account"]["retention"] == "full"


@pytest.mark.parametrize("invited,google_email", [("Alice@Example.COM", "alice@example.com"),
                                                   ("alice@example.com", "ALICE@example.com")])
def test_email_case_is_ignored(tmp_path, invited, google_email):
    async def go():
        async with public_server(tmp_path) as (srv, base, google):
            srv.accounts.invite(invited)
            flow = await oauth_flow(base, google, google_email)
            return await srv.oauth.load_access_token(flow["token"]["access_token"])

    assert run(go()).subject == "alice@example.com"


def test_changed_google_sub_is_refused(tmp_path):
    async def go():
        async with public_server(tmp_path) as (srv, base, google):
            srv.accounts.invite("alice@example.com")
            first = await oauth_flow(base, google, "alice@example.com", sub="sub-1")
            second = await oauth_flow(base, google, "alice@example.com", sub="sub-OTHER")
            return first, second

    first, second = run(go())
    assert first["token"] is not None
    assert second["callback"].status_code == 403 and second["token"] is None
    assert "location" not in second["callback"].headers


@pytest.mark.parametrize("case", ["uninvited", "disabled", "unverified"])
def test_refused_sign_ins_get_403_and_no_code(tmp_path, case):
    async def go():
        async with public_server(tmp_path) as (srv, base, google):
            if case != "uninvited":
                srv.accounts.invite("bob@example.com")
            if case == "disabled":
                srv.accounts.disable("bob@example.com")
            return await oauth_flow(base, google, "bob@example.com", verified=case != "unverified")

    flow = run(go())
    assert flow["callback"].status_code == 403
    assert flow["token"] is None and "location" not in flow["callback"].headers


def test_refresh_rotates_and_old_refresh_token_stops_working(tmp_path):
    async def go():
        async with public_server(tmp_path) as (srv, base, google):
            srv.accounts.invite("alice@example.com")
            flow = await oauth_flow(base, google, "alice@example.com")
            old = flow["token"]["refresh_token"]
            async with httpx.AsyncClient(base_url=base) as http:
                form = {"grant_type": "refresh_token", "refresh_token": old, "client_id": flow["client_id"]}
                first = await http.post("/token", data=form)
                again = await http.post("/token", data=form)
            return first, again

    first, again = run(go())
    assert first.status_code == 200 and first.json()["refresh_token"]
    assert again.status_code == 400 and again.json()["error"] == "invalid_grant"


def test_disabled_user_token_rejected_on_next_request(tmp_path):
    async def go():
        async with public_server(tmp_path) as (srv, base, _g):
            token = access_token_for(srv, "alice@example.com")
            async with httpx.AsyncClient() as http:
                headers = {"Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream"}
                body = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                    "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}}
                before = await http.post(f"{base}/mcp", json=body, headers=headers)
                srv.accounts.disable("alice@example.com")
                after = await http.post(f"{base}/mcp", json=body, headers=headers)
            return before, after

    before, after = run(go())
    assert before.status_code == 200
    assert after.status_code == 401


def test_set_data_retention_minimal_shows_in_check_status(tmp_path):
    async def go():
        async with public_server(tmp_path) as (srv, base, _g):
            token = access_token_for(srv, "alice@example.com")
            async with mcp_client(base, token) as client:
                set_ = await call(client, "set_data_retention", mode="minimal")
                status = await call(client, "check_status")
            return set_, status

    set_, status = run(go())
    assert set_["status"] == "ok" and set_["retention"] == "minimal"
    assert status["account"]["retention"] == "minimal"
    assert status["account"]["data_notice_url"]


def test_set_data_retention_is_not_a_local_tool(tmp_path):
    from test_server_inprocess import stack

    async def go():
        async with stack(tmp_path) as (client, _srv):
            return [t.name for t in (await client.list_tools()).tools]

    assert "set_data_retention" not in run(go())


def test_sweep_task_runs_and_mcp_still_serves(tmp_path):
    async def go():
        async with public_server(tmp_path) as (srv, base, _g):
            for _ in range(100):
                if srv.sweep_runs:
                    break
                await asyncio.sleep(0.05)
            token = access_token_for(srv, "alice@example.com")
            async with mcp_client(base, token) as client:
                status = await call(client, "check_status")
            return srv.sweep_runs, status

    sweeps, status = run(go())
    assert sweeps >= 1
    assert status["workers"] == [] and json.dumps(status)
