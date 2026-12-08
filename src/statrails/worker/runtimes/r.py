"""The R runtime: one Rscript process per job, from the pinned pixi env.

Rscript comes from the pixi environment (<repo>/.pixi/envs/default, or
$STATRAILS_R_ENV). $STATRAILS_RSCRIPT overrides it with any Rscript; that
runtime is reported as `managed: false` and keeps the worker's R library
paths so R can find its packages. Every other part of the isolation
contract applies to both.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from functools import cached_property
from pathlib import Path
from typing import Sequence

from statrails.paths import REPO_ROOT, RUNTIME_R_DIR
from statrails.worker.runtimes.base import FIXED_ENV, LaunchSpec, build_env

# Skip the user's and the site's R profiles and environment files, so a run
# depends only on the request and the data.
RSCRIPT_FLAGS = ("--no-init-file", "--no-site-file", "--no-environ")

# Windows has no C.UTF-8 locale: R would fall back to plain C with UTF-8 off.
# A UTF-8 character locale plus C collation gives the same behaviour as
# C.UTF-8 on Linux. The R entrypoints also set LC_COLLATE=C themselves.
if sys.platform == "win32":
    LOCALE_ENV = {"LANG": "en_US.UTF-8", "LC_COLLATE": "C"}
else:
    LOCALE_ENV = {"LC_ALL": "C.UTF-8"}

USER_LIBRARY_SENTINEL = "no-user-library"  # under the per-job HOME; never created


def default_env_prefix() -> Path:
    value = os.environ.get("STATRAILS_R_ENV")
    return Path(value).resolve() if value else REPO_ROOT / ".pixi" / "envs" / "default"


def _env_bin_dirs(prefix: Path) -> list[Path]:
    if sys.platform == "win32":
        return [prefix, prefix / "Library" / "mingw-w64" / "bin", prefix / "Library" / "usr" / "bin",
                prefix / "Library" / "bin", prefix / "Scripts", prefix / "bin"]
    return [prefix / "bin"]


def _env_rscript(prefix: Path) -> Path:
    if sys.platform == "win32":
        return prefix / "Lib" / "R" / "bin" / "x64" / "Rscript.exe"
    return prefix / "bin" / "Rscript"


def _sha256_file(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def error_response(reason: str, message: str) -> dict:
    return {"status": "error", "reason": reason, "message": message, "outputs": [], "warnings": []}


class RRuntime:
    name = "r"

    def __init__(self, env_prefix: str | os.PathLike | None = None, rscript: str | os.PathLike | None = None):
        override = rscript or os.environ.get("STATRAILS_RSCRIPT")
        if override:
            self.managed = False
            self.prefix: Path | None = None
            self.rscript = Path(override)
        else:
            self.managed = True
            self.prefix = Path(env_prefix).resolve() if env_prefix else default_env_prefix()
            self.rscript = _env_rscript(self.prefix)
            if not self.rscript.exists():
                raise RuntimeError(
                    f"No Rscript in the pixi environment {self.prefix}. Run `pixi install` in {REPO_ROOT}, "
                    "set STATRAILS_R_ENV to an installed environment, or set STATRAILS_RSCRIPT."
                )

    # ------------------------------------------------------------ launching

    def _path_dirs(self) -> list[Path]:
        return _env_bin_dirs(self.prefix) if self.managed else [self.rscript.parent]

    @cached_property
    def _parent_libs(self) -> dict[str, str]:
        """Unmanaged runtime: the worker's own R library paths, so R finds its
        packages although HOME and the user's environment files are not used.
        R_LIBS_USER is kept as set; R_LIBS is the parent's resolved .libPaths()
        (without R's own library)."""
        libs = {}
        if os.environ.get("R_LIBS_USER"):
            libs["R_LIBS_USER"] = os.environ["R_LIBS_USER"]
        proc = subprocess.run(
            [str(self.rscript), "--no-init-file", "--no-site-file", "-e",
             "cat(setdiff(.libPaths(), .Library), sep = '\\n')"],
            capture_output=True, text=True, encoding="utf-8", timeout=120,
        )
        paths = [p for p in proc.stdout.splitlines() if p.strip()]
        if os.environ.get("R_LIBS"):
            paths = os.environ["R_LIBS"].split(os.pathsep) + paths
        if paths:
            libs["R_LIBS"] = os.pathsep.join(dict.fromkeys(paths))
        return libs

    def launch_spec(self, script: str | os.PathLike, args: Sequence[str] = (), *, home: Path) -> LaunchSpec:
        home = Path(home)
        extra = {**LOCALE_ENV, "HOME": str(home), "R_USER": str(home)}
        if self.managed:
            extra["R_LIBS_USER"] = str(home / USER_LIBRARY_SENTINEL)
        else:
            extra.update(self._parent_libs)
        env = build_env(self._path_dirs(), extra)
        argv = [str(self.rscript), *RSCRIPT_FLAGS, str(script), *map(str, args)]
        return LaunchSpec(argv=argv, env=env, cwd=home)

    def launch_spec_expr(self, expr: str, args: Sequence[str] = (), *, home: Path) -> LaunchSpec:
        """Like launch_spec() for `Rscript -e <expr> <args>`."""
        return self.launch_spec("-e", [expr, *args], home=home)

    # ------------------------------------------------------------ describe

    @cached_property
    def _r_info(self) -> dict:
        with tempfile.TemporaryDirectory(prefix="statrails-describe-", ignore_cleanup_errors=True) as home:
            spec = self.launch_spec_expr(
                "cat(jsonlite::toJSON(list(r_version = paste(R.version$major, R.version$minor, sep = '.'), "
                "lib_paths = I(.libPaths()), collate = Sys.getlocale('LC_COLLATE'), utf8 = l10n_info()[['UTF-8']]), "
                "auto_unbox = TRUE))",
                home=Path(home),
            )
            proc = subprocess.run(spec.argv, env=spec.env, cwd=spec.cwd, capture_output=True, timeout=120)
        if proc.returncode != 0:
            raise RuntimeError(f"R at {self.rscript} failed to start:\n{proc.stderr.decode('utf-8', 'replace')[-2000:]}")
        return json.loads(proc.stdout.decode("utf-8"))

    def lockfile(self) -> Path | None:
        """pixi.lock of the workspace that owns the env (<ws>/.pixi/envs/<name>)."""
        if not self.managed or self.prefix.parent.name != "envs" or self.prefix.parent.parent.name != ".pixi":
            return None
        lock = self.prefix.parents[2] / "pixi.lock"
        return lock if lock.exists() else None

    def describe(self) -> dict:
        lock = self.lockfile()
        info = self._r_info
        return {
            "name": self.name,
            "managed": self.managed,
            "rscript": str(self.rscript),
            "env_name": self.prefix.name if self.managed else None,
            "lockfile_sha256": _sha256_file(lock) if lock else None,
            "r_version": info["r_version"],
            "lib_paths": info["lib_paths"],
            "isolation": {
                "flags": list(RSCRIPT_FLAGS),
                "collate": info["collate"],
                "utf8": info["utf8"],
                "tz": FIXED_ENV["TZ"],
                "threads": int(FIXED_ENV["OMP_NUM_THREADS"]),
                "profiles_skipped": True,
            },
        }

    # ------------------------------------------------------------ jobs

    async def run(self, request: dict, timeout: float) -> dict:
        """Run runtime/R/run_tool.R with the request on stdin; parse the JSON on stdout."""
        started = time.perf_counter()
        with tempfile.TemporaryDirectory(prefix="statrails-job-", ignore_cleanup_errors=True) as home:
            spec = self.launch_spec(RUNTIME_R_DIR / "run_tool.R", home=Path(home))
            proc = await asyncio.create_subprocess_exec(
                *spec.argv, env=spec.env, cwd=spec.cwd,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            try:
                stdout, stderr = await asyncio.wait_for(proc.communicate(json.dumps(request).encode("utf-8")), timeout)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
                return error_response("timeout", f"R did not finish within {timeout:.0f} s.")
        text = stdout.decode("utf-8", errors="replace").strip()
        try:
            response = json.loads(text.splitlines()[-1]) if text else None
        except json.JSONDecodeError:
            response = None
        if not isinstance(response, dict):
            tail = stderr.decode("utf-8", errors="replace")[-2000:]
            return error_response("r_failed", f"R exited with code {proc.returncode} without a JSON response. stderr:\n{tail}")
        response.setdefault("timing", {})["r_seconds"] = round(time.perf_counter() - started, 3)
        return response

    def prepare(self, spec: dict, timeout: float = 300.0) -> subprocess.CompletedProcess:
        """Run runtime/R/prepare_dataset.R with the dataset spec on stdin."""
        with tempfile.TemporaryDirectory(prefix="statrails-prepare-", ignore_cleanup_errors=True) as home:
            launch = self.launch_spec(RUNTIME_R_DIR / "prepare_dataset.R", home=Path(home))
            return subprocess.run(
                launch.argv, env=launch.env, cwd=launch.cwd, input=json.dumps(spec),
                capture_output=True, text=True, encoding="utf-8", timeout=timeout,
            )
