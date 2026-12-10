"""Append-only JSONL provenance / event log: one event per MCP call.

Every line carries `user` (the owner: an account email in public mode,
"local" otherwise). For a user on minimal retention only the keys in
MINIMAL_KEYS are written; anything else, including keys added later, is
dropped (fail closed).
"""

from __future__ import annotations

import json
import os
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

from statrails.paths import statrails_home

LOCAL_OWNER = "local"
MINIMAL_KEYS = frozenset({"ts", "event_id", "user", "mcp_tool", "tool_id", "status", "reason", "timings", "dataset_hash"})


def default_log_path() -> Path:
    return statrails_home() / "logs" / "events.jsonl"


class EventLog:
    def __init__(self, path: Path | None = None):
        self.path = Path(path or default_log_path())
        self._lock = threading.Lock()

    def new_id(self) -> str:
        return "ev_" + uuid.uuid4().hex[:16]

    def append(self, event: dict, owner: str = LOCAL_OWNER, retention: str = "full") -> dict:
        event = {"ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"), "user": owner, **event}
        event.setdefault("event_id", self.new_id())
        if retention != "full":
            event = {k: v for k, v in event.items() if k in MINIMAL_KEYS}
        line = json.dumps(event, default=str)
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
        return event

    def remove_user(self, owner: str) -> int:
        """Rewrite the log without `owner`'s lines (atomic replace, under the
        append lock). Returns how many lines were removed. Unparseable lines
        are kept."""
        with self._lock:
            if not self.path.exists():
                return 0
            kept, removed = [], 0
            with self.path.open("r", encoding="utf-8") as f:
                for line in f:
                    try:
                        mine = json.loads(line).get("user") == owner
                    except ValueError:
                        mine = False
                    if mine:
                        removed += 1
                    else:
                        kept.append(line if line.endswith("\n") else line + "\n")
            tmp = self.path.with_suffix(self.path.suffix + ".tmp")
            with tmp.open("w", encoding="utf-8", newline="\n") as f:
                f.writelines(kept)
            os.replace(tmp, self.path)
            return removed
