"""Run store: one audit card (and, for ok runs, an exported R script) per
dispatched run_tool call, under statrails_home()/runs/<run_id>/.

The audit card says what ran, on what, in which environment, and what came
out. `result.outputs_sha256` is computed here, by the server, over the
`outputs` stored in the same audit.json, so anyone holding the card can
recompute it:

    sha256(json.dumps(outputs, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8"))
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any

from statrails import __version__
from statrails.paths import REPO_ROOT, statrails_home

AUDIT_VERSION = 1
RUN_ID_RE = re.compile(r"^ev_[0-9a-f]{16}$")


def default_runs_dir() -> Path:
    return statrails_home() / "runs"


def outputs_sha256(outputs: Any) -> str:
    canonical = json.dumps(outputs, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@lru_cache(maxsize=1)
def git_commit() -> str | None:
    """The StatRails checkout's commit, if it is a git checkout."""
    try:
        proc = subprocess.run(["git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"],
                              capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    return proc.stdout.strip() or None if proc.returncode == 0 else None


def _r_version_key(v: Any) -> tuple:
    """Compare versions as R does: 3.8-6 == 3.8.6."""
    return tuple(int(p) for p in re.split(r"[.-]", str(v).strip()) if p.isdigit())


def card_environment_mismatches(card: dict, r_version: str | None, packages: dict[str, str]) -> list[str]:
    """Differences between the card's `environment` block and what the run
    used, in R's version format. An empty list means they match."""
    out = []
    for name, want in (card.get("environment") or {}).items():
        got = r_version if name == "R" else packages.get(name)
        if got is None:
            out.append(f"{name}: card {want}, not loaded in the run")
        elif _r_version_key(got) != _r_version_key(want):
            out.append(f"{name}: card {want}, run {got}")
    return out


def build_audit_card(
    *,
    run_id: str,
    card: dict,
    card_sha256: str | None,
    dataset_meta: dict,
    job: dict,
    worker: str,
    runtime: dict,
    response: dict,
    timings: dict,
) -> dict:
    """Assemble the audit card from the job, the worker's response and the
    worker's runtime description (from its hello)."""
    versions = response.get("versions") or {}
    r_version = versions.get("R") or runtime.get("r_version")
    loaded = response.get("loaded_namespaces") or {}
    packages = {**(versions.get("packages") or {}), **loaded}
    mismatches = card_environment_mismatches(card, r_version, packages)
    impl = response.get("implementation") or {}
    tool_decl = (runtime.get("tools") or {}).get(card["id"]) or {}
    outputs = response.get("outputs") or []
    return {
        "audit_version": AUDIT_VERSION,
        "run_id": run_id,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        "statrails": {"version": __version__, "git_commit": git_commit()},
        "tool": {"id": card["id"], "card_version": card["version"], "card_sha256": card_sha256},
        "dataset": {"id": dataset_meta.get("id"), "hash": dataset_meta.get("hash"), "source": dataset_meta.get("source")},
        "request": {"roles": job.get("roles"), "args": job.get("args"), "na_action": job.get("na_action")},
        "result": {
            "status": response.get("status"),
            "reason": response.get("reason"),
            "n_used": response.get("n_used"),
            "n_dropped": response.get("n_dropped"),
            "checks": response.get("checks") or [],
            "warnings": response.get("warnings") or [],
            "outputs": outputs,
            "outputs_sha256": outputs_sha256(outputs),
        },
        "implementation": {
            "calls": impl.get("calls") or tool_decl.get("calls"),
            "verified": bool(impl.get("verified")),
            "citations": tool_decl.get("citations") or {},
        },
        "environment": {
            "runtime": runtime.get("name"),
            "R": r_version,
            "loaded_namespaces": loaded,
            "managed": runtime.get("managed"),
            "lib_paths": response.get("lib_paths") or runtime.get("lib_paths"),
            "lockfile_sha256": runtime.get("lockfile_sha256"),
            "env_name": runtime.get("env_name"),
            "matches_card_environment": not mismatches,
            "card_environment_mismatches": mismatches,
            "isolation": {k: (runtime.get("isolation") or {}).get(k) for k in ("collate", "tz", "threads", "profiles_skipped")},
        },
        "worker": worker,
        "timings": timings,
    }


class RunStore:
    def __init__(self, root: Path | None = None):
        self.root = Path(root or default_runs_dir())

    def run_dir(self, run_id: str) -> Path:
        if not RUN_ID_RE.match(run_id or ""):
            raise ValueError(f"not a run id: {run_id!r}")
        return self.root / run_id

    def write(self, audit: dict, script: str | None = None) -> dict[str, str]:
        d = self.run_dir(audit["run_id"])
        d.mkdir(parents=True, exist_ok=True)
        paths = {"audit": d / "audit.json"}
        paths["audit"].write_text(json.dumps(audit, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        if script is not None:
            paths["script"] = d / "script.R"
            paths["script"].write_text(script, encoding="utf-8", newline="\n")
        return {k: str(v) for k, v in paths.items()}

    def load(self, run_id: str) -> dict | None:
        """{audit, script, paths}, or None if there is no such run."""
        try:
            d = self.run_dir(run_id)
        except ValueError:
            return None
        audit_path, script_path = d / "audit.json", d / "script.R"
        if not audit_path.exists():
            return None
        out = {"audit": json.loads(audit_path.read_text(encoding="utf-8")), "script": None,
               "paths": {"audit": str(audit_path)}}
        if script_path.exists():
            out["script"] = script_path.read_text(encoding="utf-8")
            out["paths"]["script"] = str(script_path)
        return out
