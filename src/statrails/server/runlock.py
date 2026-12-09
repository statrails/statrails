"""An OS file lock held by a running server, so the admin CLI (a separate
process) can refuse to rewrite the event log or delete runs underneath it.
The OS drops the lock when the process exits, even after a crash."""

from __future__ import annotations

import os
from pathlib import Path

from statrails.paths import statrails_home


def default_lock_path() -> Path:
    return statrails_home() / "server.lock"


class ServerLock:
    def __init__(self, path: Path | None = None):
        self.path = Path(path or default_lock_path())
        self._fd: int | None = None

    def acquire(self) -> bool:
        """Take the lock without waiting. False if another holder has it."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return False
        self._fd = fd
        return True

    def release(self) -> None:
        if self._fd is None:
            return
        try:
            if os.name == "nt":
                import msvcrt

                os.lseek(self._fd, 0, os.SEEK_SET)
                msvcrt.locking(self._fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._fd, fcntl.LOCK_UN)
        finally:
            os.close(self._fd)
            self._fd = None

    def __enter__(self) -> "ServerLock":
        return self

    def __exit__(self, *exc) -> None:
        self.release()
