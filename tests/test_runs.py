"""Audit cards, the run store and export_run (Verification #10 audit part, #18-#21)."""

import asyncio
import hashlib
import json
import shutil
from pathlib import Path

from statrails.paths import REPO_ROOT
from statrails.server.runs import RunStore, card_environment_mismatches, outputs_sha256
from statrails.worker.runtimes import default_runtimes
from statrails.worker.runtimes.r import RRuntime, default_env_prefix

from test_server_inprocess import LUNG_SEX, call, events, stack

AUDIT_FIELDS = {
    "audit_version", "run_id", "created_at", "statrails", "tool", "dataset", "request", "result",
    "implementation", "environment", "worker", "timings",
}
SUBFIELDS = {
    "statrails": {"version", "git_commit"},
    "tool": {"id", "card_version", "card_sha256"},
    "dataset": {"id", "hash", "source"},
    "request": {"roles", "args", "na_action"},
    "result": {"status", "reason", "n_used", "n_dropped", "checks", "warnings", "outputs", "outputs_sha256"},
    "implementation": {"calls", "verified", "citations"},
    "environment": {"runtime", "R", "loaded_namespaces", "managed", "lib_paths", "lockfile_sha256", "env_name",
                    "matches_card_environment", "isolation"},
}


def run_calls(tmp_path, prepared, runtimes=None):
    async def go():
        async with stack(tmp_path, prepared, runtimes=runtimes) as (client, srv):
            out = {}
            out["ok"] = await call(client, "run_tool", tool_id="survival.km_median", dataset_id="lung", roles=LUNG_SEX)
            # Dispatched, not ok: ph.ecog has a missing value.
            out["needs_decision"] = await call(client, "run_tool", tool_id="survival.logrank", dataset_id="lung",
                                               roles={**LUNG_SEX, "strata": "ph.ecog"})
            # Not dispatched: refused by the server's validation.
            out["invalid"] = await call(client, "run_tool", tool_id="survival.km_median", dataset_id="lung",
                                        roles={"time": "time", "event": "status"})
            out["export"] = await call(client, "export_run", run_id=out["ok"]["run_id"])
            out["unknown"] = await call(client, "export_run", run_id="ev_0000000000000000")
            out["traversal"] = await call(client, "export_run", run_id="../events")
            return out

    return asyncio.run(go())


def test_every_dispatched_run_has_one_audit_card(tmp_path, prepared):
    """#18 and #21."""
    out = run_calls(tmp_path, prepared)
    run_ids = [out["ok"]["run_id"], out["needs_decision"]["run_id"]]
    assert out["needs_decision"]["status"] == "needs_decision"
    assert "run_id" not in out["invalid"]
    dirs = sorted(p.name for p in (tmp_path / "runs").iterdir())
    assert dirs == sorted(run_ids)
    for run_id in run_ids:
        assert [p.name for p in (tmp_path / "runs" / run_id).iterdir() if p.suffix == ".json"] == ["audit.json"]
    logged = {e["event_id"] for e in events(tmp_path) if e["mcp_tool"] == "run_tool" and e["dispatched"]}
    assert logged == set(run_ids)
    assert out["ok"]["provenance_id"] == out["ok"]["run_id"]

    # #21: unknown ids (and anything that is not a run id) are unknown_run.
    for key in ("unknown", "traversal"):
        assert out[key]["status"] == "error" and out[key]["reason"] == "unknown_run"
    exports = [e for e in events(tmp_path) if e["mcp_tool"] == "export_run"]
    assert [e["status"] for e in exports] == ["ok", "error", "error"]


def test_ok_audit_card_fields_hash_and_environment(tmp_path, prepared):
    """#19 and #20."""
    out = run_calls(tmp_path, prepared)
    run_id = out["ok"]["run_id"]
    audit = json.loads((tmp_path / "runs" / run_id / "audit.json").read_text(encoding="utf-8"))
    assert set(audit) >= AUDIT_FIELDS
    for key, fields in SUBFIELDS.items():
        assert set(audit[key]) >= fields, key
    assert audit["run_id"] == run_id and audit["audit_version"] == 1

    # outputs_sha256: canonical JSON of the stored outputs.
    canonical = json.dumps(audit["result"]["outputs"], sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    assert audit["result"]["outputs_sha256"] == "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    assert audit["result"]["outputs"] == out["ok"]["outputs"]

    assert audit["implementation"]["calls"] == ["survival::survfit"] and audit["implementation"]["verified"] is True
    assert "survival" in audit["implementation"]["citations"]
    env = audit["environment"]
    assert env["matches_card_environment"] is True, env["card_environment_mismatches"]
    assert env["managed"] is True and env["env_name"] == "default"
    assert env["lockfile_sha256"] == "sha256:" + hashlib.sha256((REPO_ROOT / "pixi.lock").read_bytes()).hexdigest()
    assert env["R"] == "4.5.1" and env["loaded_namespaces"]["survival"] == "3.8.6"
    assert env["isolation"] == {"collate": "C", "tz": "UTC", "threads": 1, "profiles_skipped": True}
    assert audit["dataset"]["hash"] == out["ok"]["dataset_hash"] and audit["dataset"]["source"] == "survival::lung"
    assert audit["tool"]["card_sha256"].startswith("sha256:")

    # export_run returns the same card and its path.
    exp = out["export"]
    assert exp["status"] == "ok" and exp["audit"] == audit
    assert Path(exp["paths"]["audit"]) == tmp_path / "runs" / run_id / "audit.json"


def _system_rscript() -> str | None:
    found = shutil.which("Rscript")
    if found and not Path(found).resolve().is_relative_to(default_env_prefix().resolve()):
        return found
    return None


def test_unmanaged_runtime_is_recorded(tmp_path, prepared):
    """#10 (audit part): managed false, no lockfile, the run's .libPaths()."""
    rscript = _system_rscript() or str(default_runtimes()["r"].rscript)
    rt = RRuntime(rscript=rscript)
    out = run_calls(tmp_path, prepared, runtimes={"r": rt})
    audit = json.loads((tmp_path / "runs" / out["ok"]["run_id"] / "audit.json").read_text(encoding="utf-8"))
    env = audit["environment"]
    assert env["managed"] is False and env["lockfile_sha256"] is None and env["env_name"] is None
    assert env["lib_paths"] and isinstance(env["lib_paths"], list)
    if _system_rscript():
        prefix = default_env_prefix().resolve()
        assert not any(Path(p).resolve().is_relative_to(prefix) for p in env["lib_paths"])


def test_outputs_hash_ignores_key_order_but_not_values():
    a = [{"group": "Male", "median": 270.0}]
    assert outputs_sha256(a) == outputs_sha256([{"median": 270.0, "group": "Male"}])
    assert outputs_sha256(a) != outputs_sha256([{"group": "Male", "median": 270.0000001}])


def test_card_environment_comparison_uses_r_version_format():
    card = {"environment": {"R": "4.5.1", "survival": "3.8.6"}}
    assert card_environment_mismatches(card, "4.5.1", {"survival": "3.8-6"}) == []
    assert card_environment_mismatches(card, "4.5.1", {"survival": "3.8.7"}) == ["survival: card 3.8.6, run 3.8.7"]
    assert card_environment_mismatches(card, "4.5.2", {}) == [
        "R: card 4.5.1, run 4.5.2", "survival: card 3.8.6, not loaded in the run"]


def test_run_store_rejects_non_run_ids(tmp_path):
    """A path-like id must not reach a file outside the run store."""
    outside = tmp_path / "x"
    outside.mkdir()
    (outside / "audit.json").write_text('{"secret": 1}', encoding="utf-8")
    store = RunStore(tmp_path / "runs")
    assert store.load("../x") is None and store.load("ev_zz") is None
