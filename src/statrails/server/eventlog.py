"""Append-only JSONL provenance / event log: one event per MCP call."""

from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

from statrails.paths import statrails_home


def default_log_path() -> Path:
    return statrails_home() / "logs" / "events.jsonl"


class EventLog:
    def __init__(self, path: Path | None = None):
        self.path = Path(path or default_log_path())
        self._lock = threading.Lock()

    def new_id(self) -> str:
        return "ev_" + uuid.uuid4().hex[:16]

    def append(self, event: dict) -> dict:
        event = {"ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"), **event}
        event.setdefault("event_id", self.new_id())
        line = json.dumps(event, default=str)
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
        return event
