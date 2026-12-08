"""Worker WebSocket client.

Protocol (JSON text frames):
  worker -> server  {"type": "hello", "token", "worker", "datasets": [metadata], "cards": {tool_id: version}}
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
import time
from pathlib import Path

import websockets

from statrails.paths import RUNTIME_R_DIR, load_cards, rscript_cmd
from statrails.worker.datasets import PreparedDataset

log = logging.getLogger("statrails.worker")

PROTOCOL_VERSION = 1


class Worker:
    def __init__(
        self,
        server_url: str,
        token: str,
        name: str,
        datasets: dict[str, PreparedDataset],
        cards_dir: Path,
        job_timeout: float = 100.0,
    ):
        self.server_url = server_url
        self.token = token
        self.name = name
        self.datasets = datasets
        self.cards_dir = Path(cards_dir)
        self.job_timeout = job_timeout
        self.cards = load_cards(self.cards_dir)

    # ------------------------------------------------------------ messages

    def hello(self) -> dict:
        return {
            "type": "hello",
            "protocol": PROTOCOL_VERSION,
            "token": self.token,
            "worker": self.name,
            "datasets": [d.metadata for d in self.datasets.values()],
            "cards": {tool_id: card["version"] for tool_id, card in self.cards.items()},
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
        }
        return await run_r_tool(request, self.job_timeout)

    # ----------------------------------------------------------- connection

    async def serve_once(self) -> None:
        """Connect, say hello, then handle jobs until the connection closes."""
        async with websockets.connect(self.server_url, max_size=2**24) as ws:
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


def _error(reason: str, message: str) -> dict:
    return {"status": "error", "reason": reason, "message": message, "outputs": [], "warnings": []}


async def run_r_tool(request: dict, timeout: float) -> dict:
    """Run runtime/R/run_tool.R with the request on stdin; parse the JSON on stdout."""
    started = time.perf_counter()
    proc = await asyncio.create_subprocess_exec(
        *rscript_cmd(),
        str(RUNTIME_R_DIR / "run_tool.R"),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(json.dumps(request).encode()), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return _error("timeout", f"R did not finish within {timeout:.0f} s.")
    text = stdout.decode("utf-8", errors="replace").strip()
    try:
        response = json.loads(text.splitlines()[-1]) if text else None
    except json.JSONDecodeError:
        response = None
    if not isinstance(response, dict):
        tail = stderr.decode("utf-8", errors="replace")[-2000:]
        return _error("r_failed", f"R exited with code {proc.returncode} without a JSON response. stderr:\n{tail}")
    response.setdefault("timing", {})["r_seconds"] = round(time.perf_counter() - started, 3)
    return response
