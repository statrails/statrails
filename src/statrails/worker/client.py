"""Worker WebSocket client.

Protocol 2 (JSON text frames):
  worker -> server  {"type": "hello", "protocol": 2, "token", "worker", "datasets": [metadata],
                     "cards": {tool_id: version}, "runtimes": {name: describe()}}
  server -> worker  {"type": "welcome"} | {"type": "error", "message"} (then close)
  server -> worker  {"type": "job", "job_id", "tool_id", "card_version", "dataset_id", "roles", "args", "na_action"}
  worker -> server  {"type": "result", "job_id", "response": {...}, "timing": {...}}

Only metadata and tool outputs (summary tables) leave the worker; row-level
data stays in the local parquet cache.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import ssl
import time
from pathlib import Path

import websockets

from statrails.paths import load_cards
from statrails.worker.datasets import PreparedDataset
from statrails.worker.runtimes import Runtime, default_runtimes
from statrails.worker.runtimes.r import error_response as _error

log = logging.getLogger("statrails.worker")


def tls_context(server_url: str) -> ssl.SSLContext | None:
    """Certificate verification for wss:// servers: the file in $SSL_CERT_FILE
    if set (e.g. a company proxy CA), else certifi's Mozilla bundle. Not the OS
    store: on Windows, Python 3.11 (OpenSSL 1.1.1) rejects the valid Let's
    Encrypt chain of api.statrails.com as "certificate has expired" through it."""
    if not server_url.startswith("wss://"):
        return None
    cafile = os.environ.get("SSL_CERT_FILE")
    if not cafile:
        import certifi

        cafile = certifi.where()
    return ssl.create_default_context(cafile=cafile)

PROTOCOL_VERSION = 2


class Worker:
    def __init__(
        self,
        server_url: str,
        token: str,
        name: str,
        datasets: dict[str, PreparedDataset],
        cards_dir: Path,
        job_timeout: float = 100.0,
        runtimes: dict[str, Runtime] | None = None,
    ):
        self.server_url = server_url
        self.token = token
        self.name = name
        self.datasets = datasets
        self.cards_dir = Path(cards_dir)
        self.job_timeout = job_timeout
        self.cards = load_cards(self.cards_dir)
        self.runtimes = default_runtimes() if runtimes is None else runtimes

    # ------------------------------------------------------------ messages

    def hello(self) -> dict:
        return {
            "type": "hello",
            "protocol": PROTOCOL_VERSION,
            "token": self.token,
            "worker": self.name,
            "datasets": [d.metadata for d in self.datasets.values()],
            "cards": {tool_id: card["version"] for tool_id, card in self.cards.items()},
            "runtimes": {name: rt.describe() for name, rt in self.runtimes.items()},
        }

    async def run_job(self, job: dict) -> dict:
        """Run one job and return the result message."""
        started = time.perf_counter()
        response = await self._execute(job)
        return {
            "type": "result",
            "job_id": job.get("job_id"),
            "worker": self.name,
            "response": response,
            "timing": {"worker_seconds": round(time.perf_counter() - started, 3)},
        }

    async def _execute(self, job: dict) -> dict:
        tool_id = job.get("tool_id")
        card = self.cards.get(tool_id)
        if card is None:
            return _error("unknown_tool", f"The worker has no card for '{tool_id}' in {self.cards_dir}.")
        if card["version"] != job.get("card_version"):
            return _error(
                "card_version_mismatch",
                f"Card version mismatch for {tool_id}: server has {job.get('card_version')}, "
                f"worker has {card['version']} (cards: {self.cards_dir}). Update the worker's cards "
                "or restart it against the same toolkits/ as the server.",
            )
        runtime_name = card.get("runtime", "r")
        runtime = self.runtimes.get(runtime_name)
        if runtime is None:
            return _error(
                "unsupported_runtime",
                f"Card {tool_id} needs the '{runtime_name}' runtime, which this worker does not have "
                f"(it has: {', '.join(sorted(self.runtimes)) or 'none'}).",
            )
        ds = self.datasets.get(job.get("dataset_id"))
        if ds is None:
            return _error("unknown_dataset", f"The worker does not serve dataset '{job.get('dataset_id')}'.")

        request = {
            "tool_id": tool_id,
            "roles": job.get("roles") or {},
            "args": job.get("args") or {},
            "na_action": job.get("na_action") or "refuse",
            "data_path": str(ds.data_path),
            "cards_dir": str(self.cards_dir),
            "dataset": ds.job_dataset(),
            "run_id": job.get("run_id"),
            "lockfile_sha256": (runtime.describe() or {}).get("lockfile_sha256"),
        }
        response = await runtime.run(request, self.job_timeout)
        # Export part 1: the standalone prep.py that rebuilds the prepared data.
        if response.get("status") == "ok" and response.get("script"):
            response["prep_script"] = ds.prep_script
        return response

    # ----------------------------------------------------------- connection

    async def serve_once(self) -> None:
        """Connect, say hello, then handle jobs until the connection closes."""
        async with websockets.connect(self.server_url, max_size=2**24, ssl=tls_context(self.server_url)) as ws:
            await ws.send(json.dumps(self.hello()))
            reply = json.loads(await ws.recv())
            if reply.get("type") != "welcome":
                raise PermissionError(reply.get("message") or f"Server refused the worker: {reply}")
            log.info("connected to %s as %s with datasets %s", self.server_url, self.name, list(self.datasets))
            send_lock = asyncio.Lock()
            tasks: set[asyncio.Task] = set()

            async def handle(job: dict) -> None:
                result = await self.run_job(job)
                async with send_lock:
                    await ws.send(json.dumps(result))

            async for raw in ws:
                msg = json.loads(raw)
                if msg.get("type") == "job":
                    task = asyncio.create_task(handle(msg))
                    tasks.add(task)
                    task.add_done_callback(tasks.discard)

    async def run_forever(self, max_backoff: float = 30.0) -> None:
        """Keep a connection open, reconnecting with exponential backoff."""
        backoff = 1.0
        while True:
            try:
                await self.serve_once()
                backoff = 1.0
                log.warning("connection closed; reconnecting")
            except PermissionError as e:
                log.error("server refused the worker: %s", e)
                raise
            except (OSError, websockets.exceptions.WebSocketException) as e:
                log.warning("connection failed (%s); retrying in %.0f s", e, backoff)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, max_backoff)

