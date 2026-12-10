"""Public-mode test helpers: a server with Google OAuth against a fake Google
(httpx MockTransport, never the real one), MCP clients signed in as given
users, and scripted workers that answer jobs without R."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import json
import secrets
import time
from urllib.parse import parse_qs, urlparse

import httpx
import uvicorn
import websockets
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared._httpx_utils import create_mcp_http_client

from statrails.server.accounts import Accounts
from statrails.server.app import StatRailsServer
from statrails.server.oauth import PublicConfig

from test_server_inprocess import free_port

GOOGLE_CLIENT_ID = "test-google-client.apps.googleusercontent.com"
REDIRECT_URI = "http://localhost:53682/callback"


def unsigned_jwt(claims: dict) -> str:
    def b64(obj) -> str:
        return base64.urlsafe_b64encode(json.dumps(obj).encode()).rstrip(b"=").decode()
    return f"{b64({'alg': 'RS256', 'typ': 'JWT'})}.{b64(claims)}.c2ln"


class FakeGoogle:
    """Stands in for Google's token endpoint. Set `claims` (or call `user`)
    before the callback; every token exchange is recorded."""

    def __init__(self):
        self.claims: dict = {}
        self.requests: list[dict] = []
        self.transport = httpx.MockTransport(self._handle)

    def user(self, email: str, sub: str = "sub-1", verified=True) -> None:
        self.claims = {"iss": "https://accounts.google.com", "aud": GOOGLE_CLIENT_ID, "exp": time.time() + 600,
                       "email": email, "sub": sub, "email_verified": verified}

    def _handle(self, request: httpx.Request) -> httpx.Response:
        assert request.url == "https://oauth2.googleapis.com/token", request.url
        form = dict(parse_qs(request.content.decode()))
        self.requests.append({k: v[0] for k, v in form.items()})
        return httpx.Response(200, json={"access_token": "g", "id_token": unsigned_jwt(self.claims)})


@contextlib.asynccontextmanager
async def public_server(tmp_path, **kwargs):
    """Start a public-mode server on a free port; yield (srv, base_url, google)."""
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    google = FakeGoogle()
    accounts = Accounts(tmp_path / "accounts.db")
    srv = StatRailsServer(token="", log_path=tmp_path / "events.jsonl", runs_dir=tmp_path / "runs",
                          public=PublicConfig(base, GOOGLE_CLIENT_ID, "google-secret"), accounts=accounts,
                          google_transport=google.transport, **kwargs)
    userver = uvicorn.Server(uvicorn.Config(srv.asgi_app(), host="127.0.0.1", port=port, log_level="warning"))
    task = asyncio.create_task(userver.serve())
    while not userver.started:
        await asyncio.sleep(0.05)
    try:
        yield srv, base, google
    finally:
        userver.should_exit = True
        await task


def access_token_for(srv: StatRailsServer, email: str) -> str:
    """A bearer token for an invited user, without the browser flow (test_oauth covers the flow)."""
    if srv.accounts.user(email) is None:
        srv.accounts.invite(email)
    return srv.accounts.issue_tokens("test-client", email, [], srv.public.resource_url)["access_token"]


@contextlib.asynccontextmanager
async def mcp_client(base: str, token: str):
    http = create_mcp_http_client(headers={"Authorization": f"Bearer {token}"})
    async with http:
        async with Client(streamable_http_client(f"{base}/mcp", http_client=http)) as client:
            yield client


async def call(client, tool, **arguments) -> dict:
    res = await client.call_tool(tool, arguments)
    assert not res.is_error, res.content
    return json.loads(res.content[0].text)


def pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(32)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


async def oauth_flow(base: str, google: FakeGoogle, email: str, sub: str = "sub-1", verified=True) -> dict:
    """register -> authorize -> (fake) Google -> callback -> token. Returns
    {"callback": response, "token": token response json or None, ...}."""
    async with httpx.AsyncClient(base_url=base) as http:
        reg = await http.post("/register", json={
            "redirect_uris": [REDIRECT_URI], "token_endpoint_auth_method": "none",
            "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
            "client_name": "test"})
        assert reg.status_code == 201, reg.text
        client_id = reg.json()["client_id"]
        verifier, challenge = pkce()
        auth = await http.get("/authorize", params={
            "response_type": "code", "client_id": client_id, "redirect_uri": REDIRECT_URI,
            "code_challenge": challenge, "code_challenge_method": "S256", "state": "client-state",
            "resource": f"{base}/mcp"})
        assert auth.status_code == 302, auth.text
        google_url = urlparse(auth.headers["location"])
        assert google_url.netloc == "accounts.google.com"
        gq = {k: v[0] for k, v in parse_qs(google_url.query).items()}
        google.user(email, sub=sub, verified=verified)
        cb = await http.get("/oauth/google/callback", params={"state": gq["state"], "code": "google-code"})
        out = {"callback": cb, "google_query": gq, "client_id": client_id, "token": None}
        if cb.status_code != 302:
            return out
        back = urlparse(cb.headers["location"])
        bq = {k: v[0] for k, v in parse_qs(back.query).items()}
        assert bq["state"] == "client-state"
        tok = await http.post("/token", data={
            "grant_type": "authorization_code", "code": bq["code"], "redirect_uri": REDIRECT_URI,
            "client_id": client_id, "code_verifier": verifier, "resource": f"{base}/mcp"})
        assert tok.status_code == 200, tok.text
        out["token"] = tok.json()
        return out


def synthetic_meta(ds_id: str) -> dict:
    """Small dataset metadata with time/event/group columns (no R needed)."""
    return {
        "id": ds_id, "description": f"synthetic {ds_id}", "n_rows": 100, "hash": f"sha256:{ds_id}",
        "columns": [
            {"name": "t", "type": "numeric", "role": "time", "n_missing": 0},
            {"name": "e", "type": "integer", "role": "event", "n_missing": 0},
            {"name": "arm", "type": "factor", "levels": ["A", "B"], "n_levels": 2, "n_missing": 0},
        ],
    }


class ScriptedWorker:
    """A worker that says hello and answers every job with an ok result naming itself.
    `hold` (an asyncio.Event) makes it wait before answering."""

    def __init__(self, base: str, token: str, name: str, dataset_ids: list[str], hold: asyncio.Event | None = None,
                 features: list[str] | None = None):
        self.url = base.replace("http://", "ws://") + "/worker"
        self.features = features  # None: a worker from before hello "features"
        self.token, self.name, self.dataset_ids, self.hold = token, name, dataset_ids, hold
        self.jobs: list[dict] = []
        self.reply: dict | None = None
        self.close_code: int | None = None
        self.connected = asyncio.Event()
        self.task: asyncio.Task | None = None

    def hello(self) -> dict:
        extra = {} if self.features is None else {"features": self.features}
        return {"type": "hello", "protocol": 2, "token": self.token, "worker": self.name,
                "datasets": [synthetic_meta(d) for d in self.dataset_ids], "cards": {}, "runtimes": {}, **extra}

    async def _run(self) -> None:
        async with websockets.connect(self.url, max_size=None) as ws:
            await ws.send(json.dumps(self.hello()))
            self.reply = json.loads(await ws.recv())
            if self.reply.get("type") != "welcome":
                with contextlib.suppress(websockets.ConnectionClosed):
                    await ws.recv()
                self.close_code = ws.close_code
                self.connected.set()
                return
            self.connected.set()
            try:
                async for raw in ws:
                    job = json.loads(raw)
                    self.jobs.append(job)
                    if self.hold is not None:
                        await self.hold.wait()
                    response = {"status": "ok", "outputs": [{"name": "worker", "value": self.name}], "n_used": 100,
                                "n_dropped": 0}
                    if job.get("type") == "profile":
                        response = {"status": "ok", "dataset_id": job["dataset_id"], "columns": [{"name": self.name}],
                                    "findings": [{"kind": "constant"}], "derived": []}
                    await ws.send(json.dumps({"type": "result", "job_id": job["job_id"], "response": response}))
            except websockets.ConnectionClosed:
                pass
            self.close_code = ws.close_code

    async def start(self) -> "ScriptedWorker":
        self.task = asyncio.create_task(self._run())
        await asyncio.wait_for(self.connected.wait(), 10)
        return self

    async def stop(self) -> None:
        if self.task:
            self.task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self.task
