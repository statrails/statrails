"""In-memory registry of connected workers, their datasets and pending jobs.

Workers and datasets are namespaced by owner: the account the worker's token
belongs to in public mode, "local" otherwise. Two owners can both serve a
dataset called `adtte`; each only ever sees and runs their own.
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable

JOB_TIMEOUT = 120.0
LOCAL_OWNER = "local"


class NoWorkerError(Exception):
    pass


class HelloRefused(Exception):
    """A worker hello the registry will not accept; the message goes to the worker."""


@dataclass
class WorkerConn:
    name: str
    send: Callable[[dict], Awaitable[None]]
    datasets: dict[str, dict]
    cards: dict[str, str]
    runtimes: dict[str, dict] = field(default_factory=dict)
    connected_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds"))
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    pending: set[str] = field(default_factory=set)
    owner: str = LOCAL_OWNER
    token_sha256: str | None = None  # public mode: rechecked before each dispatch
    close: Callable[[int], Awaitable[None]] | None = None  # closes the WebSocket with a code
    features: frozenset[str] = frozenset()  # optional messages the worker answers (hello "features")


@dataclass
class Limits:
    """Per-owner caps. None disables a cap (local mode)."""

    max_workers: int | None = None
    max_datasets: int | None = None
    max_concurrent_runs: int | None = None
    max_runs_per_minute: int | None = None


PUBLIC_LIMITS = Limits(max_workers=3, max_datasets=50, max_concurrent_runs=2, max_runs_per_minute=30)


class Registry:
    def __init__(self, trace_path: Path | None = None, limits: Limits | None = None):
        self.workers: dict[tuple[str, str], WorkerConn] = {}
        self.dataset_owner: dict[tuple[str, str], str] = {}  # (owner, dataset_id) -> worker name
        self.pending: dict[str, asyncio.Future] = {}
        self.trace_path = trace_path
        self.limits = limits or Limits()
        self._running: dict[str, int] = {}
        self._recent: dict[str, deque[float]] = {}

    # ------------------------------------------------------------ tracing

    def trace(self, direction: str, worker: str, message: Any) -> None:
        """Append every WebSocket message to a JSONL file when tracing is on."""
        if not self.trace_path:
            return
        self.trace_path.parent.mkdir(parents=True, exist_ok=True)
        with self.trace_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"direction": direction, "worker": worker, "message": message}) + "\n")

    # ------------------------------------------------------------ workers

    def workers_of(self, owner: str = LOCAL_OWNER) -> list[WorkerConn]:
        return [c for (o, _), c in self.workers.items() if o == owner]

    def check_hello(self, conn: WorkerConn) -> None:
        """Raise HelloRefused if adding `conn` would clash with another of the
        owner's workers or exceed the owner's caps. A reconnect under the same
        name replaces the old connection, so it is left out of the checks."""
        others = [c for c in self.workers_of(conn.owner) if c.name != conn.name]
        for c in others:
            clash = sorted(set(c.datasets) & set(conn.datasets))
            if clash:
                raise HelloRefused(
                    f"Dataset id(s) {', '.join(clash)} are already served by your worker '{c.name}'. "
                    "Rename them or disconnect that worker first."
                )
        lim = self.limits
        if lim.max_workers is not None and len(others) + 1 > lim.max_workers:
            raise HelloRefused(f"At most {lim.max_workers} connected workers per account.")
        n = sum(len(c.datasets) for c in others) + len(conn.datasets)
        if lim.max_datasets is not None and n > lim.max_datasets:
            raise HelloRefused(f"At most {lim.max_datasets} datasets per account; this worker would bring you to {n}.")

    def add_worker(self, conn: WorkerConn) -> None:
        self.check_hello(conn)
        old = self.workers.get((conn.owner, conn.name))
        if old is not None:
            self.remove_worker(old)
        self.workers[(conn.owner, conn.name)] = conn
        for ds_id in conn.datasets:
            self.dataset_owner[(conn.owner, ds_id)] = conn.name

    def remove_worker(self, conn: WorkerConn) -> None:
        key = (conn.owner, conn.name)
        if self.workers.get(key) is conn:
            del self.workers[key]
        for (owner, ds_id), name in list(self.dataset_owner.items()):
            if owner == conn.owner and name == conn.name and self.workers.get((owner, name)) is None:
                del self.dataset_owner[(owner, ds_id)]
        for job_id in list(conn.pending):
            fut = self.pending.pop(job_id, None)
            if fut is not None and not fut.done():
                fut.set_exception(ConnectionError(f"Worker '{conn.name}' disconnected while running the job."))

    def dataset(self, ds_id: str, owner: str = LOCAL_OWNER) -> tuple[WorkerConn, dict] | None:
        name = self.dataset_owner.get((owner, ds_id))
        conn = self.workers.get((owner, name)) if name else None
        if conn is None:
            return None
        return conn, conn.datasets[ds_id]

    def all_datasets(self, owner: str = LOCAL_OWNER) -> list[tuple[str, dict]]:
        return [(conn.name, meta) for conn in self.workers_of(owner) for meta in conn.datasets.values()]

    def dataset_ids(self, owner: str = LOCAL_OWNER) -> list[str]:
        return sorted(ds for (o, ds) in self.dataset_owner if o == owner)

    # ------------------------------------------------------------- limits

    def start_run(self, owner: str) -> str | None:
        """Count a run_tool or profile_dataset call against the owner's caps. Returns a refusal
        message, or None (then call finish_run when the call ends)."""
        lim, now = self.limits, time.monotonic()
        recent = self._recent.setdefault(owner, deque())
        while recent and now - recent[0] >= 60:
            recent.popleft()
        if lim.max_runs_per_minute is not None and len(recent) >= lim.max_runs_per_minute:
            return f"At most {lim.max_runs_per_minute} run_tool/profile_dataset calls per minute; wait and retry."
        if lim.max_concurrent_runs is not None and self._running.get(owner, 0) >= lim.max_concurrent_runs:
            return f"At most {lim.max_concurrent_runs} run_tool/profile_dataset calls at a time; wait for one to finish."
        recent.append(now)
        self._running[owner] = self._running.get(owner, 0) + 1
        return None

    def finish_run(self, owner: str) -> None:
        self._running[owner] = max(0, self._running.get(owner, 0) - 1)

    # --------------------------------------------------------------- jobs

    async def dispatch(self, conn: WorkerConn, job: dict, timeout: float = JOB_TIMEOUT) -> tuple[dict, float]:
        """Send a job to a worker and wait for its result. Returns (result, seconds)."""
        job_id = job.setdefault("job_id", uuid.uuid4().hex)
        fut = asyncio.get_running_loop().create_future()
        self.pending[job_id] = fut
        conn.pending.add(job_id)
        started = time.perf_counter()
        try:
            async with conn.lock:
                self.trace("to_worker", conn.name, job)
                await conn.send(job)
            result = await asyncio.wait_for(fut, timeout)
        finally:
            self.pending.pop(job_id, None)
            conn.pending.discard(job_id)
        return result, time.perf_counter() - started

    def resolve(self, conn: WorkerConn, message: dict) -> None:
        """Hand a worker's result to the waiting call. Only jobs dispatched to
        this connection can be resolved by it."""
        job_id = message.get("job_id")
        if job_id not in conn.pending:
            return
        fut = self.pending.get(job_id)
        if fut is not None and not fut.done():
            fut.set_result(message)
