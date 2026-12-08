"""Registered runtimes. A card picks one with its optional `runtime` field
(default "r"); a card naming an unregistered runtime gets
`error: unsupported_runtime` and no process is started."""

from __future__ import annotations

from functools import lru_cache

from statrails.worker.runtimes.base import LaunchSpec, Runtime, build_env
from statrails.worker.runtimes.r import RRuntime

RUNTIMES: dict[str, type] = {"r": RRuntime}


@lru_cache(maxsize=1)
def default_runtimes() -> dict[str, Runtime]:
    """One instance of each registered runtime, shared by the process (so each
    runtime is described once)."""
    return {name: cls() for name, cls in RUNTIMES.items()}


def r_runtime() -> RRuntime:
    return default_runtimes()["r"]


__all__ = ["LaunchSpec", "RRuntime", "RUNTIMES", "Runtime", "build_env", "default_runtimes", "r_runtime"]
