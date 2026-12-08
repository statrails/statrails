"""Runtime adapter: how the worker starts a statistical runtime for a job.

Every runtime honours the same isolation contract, checked for each
registered runtime by tests/test_runtime_conformance.py:

- The child process gets an allowlisted environment built by build_env(),
  never the worker's own environment. A variable set in the worker and not
  on the allowlist is not visible to the job.
- Time zone and thread counts are fixed (TZ=UTC, one BLAS/OpenMP thread).
- The working directory and HOME are a per-job empty directory.
- The runtime's own start-up files (user/site profiles, user environment
  files) are not read.

launch_spec() returns the exact argv, environment and working directory.
Jobs, dataset preparation and the conformance tests all launch through it,
so what the tests check is what jobs run with.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, Sequence

FIXED_ENV = {
    "TZ": "UTC",
    "OMP_NUM_THREADS": "1",
    "OPENBLAS_NUM_THREADS": "1",
    "MKL_NUM_THREADS": "1",
}

# Variables passed through from the worker's environment when set. On Windows
# PROCESSOR_ARCHITECTURE is needed by arrow's native library (without it R
# crashes on exit after loading arrow).
_PASSTHROUGH_WINDOWS = ("SYSTEMROOT", "WINDIR", "PROCESSOR_ARCHITECTURE", "TEMP", "TMP")
_PASSTHROUGH_POSIX = ("TMPDIR",)


@dataclass(frozen=True)
class LaunchSpec:
    argv: list[str]
    env: dict[str, str]
    cwd: Path


def system_path_dirs() -> list[str]:
    if sys.platform == "win32":
        root = os.environ.get("SYSTEMROOT", r"C:\Windows")
        return [os.path.join(root, "System32"), root]
    return ["/usr/bin", "/bin"]


def build_env(path_dirs: Sequence[str | os.PathLike], extra: dict[str, str] | None = None) -> dict[str, str]:
    """An allowlisted environment: system essentials, a constructed PATH
    (`path_dirs` first, then system directories), the fixed variables, and
    `extra`. Nothing else is inherited from the worker."""
    env: dict[str, str] = {}
    names = _PASSTHROUGH_WINDOWS if sys.platform == "win32" else _PASSTHROUGH_POSIX
    for name in names:
        value = os.environ.get(name)
        if value:
            env[name] = value
    if sys.platform == "win32" and "TEMP" in env:
        env["TMPDIR"] = env["TEMP"]
    env["PATH"] = os.pathsep.join([str(p) for p in path_dirs] + system_path_dirs())
    env.update(FIXED_ENV)
    env.update(extra or {})
    return env


class Runtime(Protocol):
    """What the worker needs from a runtime."""

    name: str

    def describe(self) -> dict:
        """Versions, lockfile hash and isolation settings, sent in the worker hello."""

    async def run(self, request: dict, timeout: float) -> dict:
        """Run one tool request and return the response dict."""

    def prepare(self, spec: dict, timeout: float = 300.0):
        """Prepare a dataset from its spec (returns a CompletedProcess)."""

    def launch_spec(self, script: str | os.PathLike, args: Sequence[str] = (), *, home: Path) -> LaunchSpec:
        """Exact argv, environment and working directory for running `script`."""
