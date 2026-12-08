"""In-memory registry of connected workers, their datasets and pending jobs."""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable

JOB_TIMEOUT = 120.0


class NoWorkerError(Exception):
    pass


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


class Registry:
    def __init__(self, trace_path: Path | None = None):
        self.workers: dict[str, WorkerConn] = {}
        self.dataset_owner: dict[str, str] = {}
        self.pending: dict[str, asyncio.Future] = {}
        self.trace_path = trace_path

    # ------------------------------------------------------------ tracing

    def trace(self, direction: str, worker: str, message: Any) -> None:
        """Append every WebSocket message to a JSONL file when tracing is on."""
        if not self.trace_path:
            return
        self.trace_path.parent.mkdir(parents=True, exist_ok=True)
        with self.trace_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"direction": direction, "worker": worker, "message": message}) + "\n")

    # ------------------------------------------------------------ workers

    def add_worker(self, conn: WorkerConn) -> None:
        old = self.workers.get(conn.name)
        if old is not None:
            self.remove_worker(old)
        self.workers[conn.name] = conn
        for ds_id in conn.datasets:
            self.dataset_owner[ds_id] = conn.name

    def remove_worker(self, conn: WorkerConn) -> None:
        if self.workers.get(conn.name) is conn:
            del self.workers[conn.name]
        for ds_id, owner in list(self.dataset_owner.items()):
            if owner == conn.name and self.workers.get(owner) is None:
                del self.dataset_owner[ds_id]
        for job_id in list(conn.pending):
            fut = self.pending.pop(job_id, None)
            if fut is not None and not fut.done():
                fut.set_exception(ConnectionError(f"Worker '{conn.name}' disconnected while running the job."))

    def dataset(self, ds_id: str) -> tuple[WorkerConn, dict] | None:
        owner = self.dataset_owner.get(ds_id)
        conn = self.workers.get(owner) if owner else None
        if conn is None:
            return None
        return conn, conn.datasets[ds_id]

    def all_datasets(self) -> list[tuple[str, dict]]:
        return [(conn.name, meta) for conn in self.workers.values() for meta in conn.datasets.values()]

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
        fut = self.pending.get(message.get("job_id"))
        if fut is not None and not fut.done():
            fut.set_result(message)
