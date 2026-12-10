"""Registration status surfacing (data registration plan M3: #17-#20, #36)."""

from __future__ import annotations

import asyncio
import json
import textwrap
from pathlib import Path

from statrails.data import confirm
from statrails.paths import TOOLKITS_DIR
from statrails.server.app import DRAFT_WARNING, StatRailsServer
from statrails.server.registry import WorkerConn
from statrails.worker.client import Worker
from statrails.worker.datasets import DEFAULT_CONFIG, load_config, prepare_all

CSV = "time,event,grp\n" + "".join(f"{t},{t % 2},{'ab'[t % 2]}\n" for t in range(1, 21))

YAML = """
datasets:
  base:
    source: d.csv
    serve: false
  surv:
    from: base
    column_roles: {time: time, event: event}
"""


def setup(tmp: Path) -> Path:
    (tmp / "d.csv").write_text(CSV, encoding="utf-8")
    (tmp / "datasets.yaml").write_text(textwrap.dedent(YAML), encoding="utf-8")
    return tmp / "datasets.yaml"


def ok_server(tmp_path: Path, meta: dict) -> StatRailsServer:
    """A server whose stub worker answers every job with an ok result."""
    srv = StatRailsServer(token="t", log_path=tmp_path / "events.jsonl", runs_dir=tmp_path / "runs")
    conn = None

    async def send(job):
        resp = {"status": "ok", "outputs": {}, "n_used": 20, "n_dropped": 0, "warnings": [], "messages": [],
                "versions": {"R": "4.5.1", "packages": {}}, "script": "# script", "prep_script": "# prep"}
        asyncio.get_running_loop().call_soon(srv.registry.resolve, conn,
                                             {"type": "result", "job_id": job["job_id"], "response": resp})

    conn = WorkerConn(name="stub", send=send, datasets={meta["id"]: meta}, cards={})
    srv.registry.add_worker(conn)
    return srv


def test_shipped_datasets_are_confirmed(tmp_path):
    """#36: every shipped dataset's recipe matches the shipped confirmations."""
    prepared = prepare_all(cache_dir=tmp_path)
    assert set(prepared) == set(load_config())
    assert {k: p.metadata["status"] for k, p in prepared.items()} == {k: "confirmed" for k in prepared}
    assert confirm.confirmations_path(DEFAULT_CONFIG).is_file()


def test_new_dataset_is_draft_then_confirmed(tmp_path):
    """#17: draft until confirmed; confirming flips status without rebuilding."""
    cfg = setup(tmp_path)
    p = prepare_all(cfg, tmp_path / "cache")["surv"]
    assert p.metadata["status"] == "draft" and "status_note" not in p.metadata
    confirm.confirm(confirm.confirmations_path(cfg), "surv", p.recipe_hash, "tester")
    again = prepare_all(cfg, tmp_path / "cache")["surv"]
    assert again.metadata["status"] == "confirmed"
    assert again.metadata["hash"] == p.metadata["hash"]


def test_changed_since_confirmed_note(tmp_path):
    """#17: a recipe change after confirmation makes it draft with a note."""
    cfg = setup(tmp_path)
    p = prepare_all(cfg, tmp_path / "cache")["surv"]
    confirm.confirm(confirm.confirmations_path(cfg), "surv", p.recipe_hash, "tester")
    cfg.write_text(cfg.read_text(encoding="utf-8") + "    description: changed\n", encoding="utf-8")
    again = prepare_all(cfg, tmp_path / "cache")["surv"]
    assert again.metadata["status"] == "draft"
    assert again.metadata["status_note"] == "changed since confirmed"


def test_unserved_dataset_not_in_hello(tmp_path):
    """#20: `serve: false` datasets are prepared for their views but not served."""
    cfg = setup(tmp_path)
    served = prepare_all(cfg, tmp_path / "cache")
    assert set(served) == {"surv"}
    assert set(prepare_all(cfg, tmp_path / "cache", include_unserved=True)) == {"base", "surv"}
    hello = Worker("ws://unused", "t", "w", served, TOOLKITS_DIR).hello()
    assert [d["id"] for d in hello["datasets"]] == ["surv"]


def test_status_in_check_status_and_describe(tmp_path):
    """check_status and describe_dataset show the status; columns show levels_source."""
    cfg = setup(tmp_path)
    meta = prepare_all(cfg, tmp_path / "cache")["surv"].metadata
    srv = ok_server(tmp_path, meta)
    entry = srv.check_status()["datasets"][0]
    assert entry["status"] == "draft"
    desc = srv.describe_dataset("surv")
    assert desc["dataset_status"] == "draft" and desc["dataset_status_note"] == DRAFT_WARNING
    grp = next(c for c in desc["columns"] if c["name"] == "grp")
    assert grp["levels_source"] == "inferred"


def test_draft_warning_on_run_and_audit_card(tmp_path):
    """#18: a run on a draft dataset carries the warning; the audit card records status and recipe hash."""
    cfg = setup(tmp_path)
    meta = prepare_all(cfg, tmp_path / "cache")["surv"].metadata
    srv = ok_server(tmp_path, meta)
    resp = asyncio.run(srv.run_tool("survival.km_median", "surv", {"time": "time", "event": "event"}, {}, "refuse"))
    assert resp["status"] == "ok", resp
    assert resp["dataset_status"] == "draft"
    assert any(DRAFT_WARNING in w for w in resp["warnings"])
    audit = json.loads(next((tmp_path / "runs").rglob("audit.json")).read_text(encoding="utf-8"))
    assert audit["dataset"]["status"] == "draft"
    assert audit["dataset"]["recipe_hash"] == meta["recipe_hash"]


def test_no_warning_when_confirmed(tmp_path):
    """#19: no warning; the audit card records confirmed and the sidecar's recipe hash."""
    cfg = setup(tmp_path)
    p = prepare_all(cfg, tmp_path / "cache")["surv"]
    confirm.confirm(confirm.confirmations_path(cfg), "surv", p.recipe_hash, "tester")
    meta = prepare_all(cfg, tmp_path / "cache")["surv"].metadata
    assert meta["status"] == "confirmed"
    srv = ok_server(tmp_path, meta)
    resp = asyncio.run(srv.run_tool("survival.km_median", "surv", {"time": "time", "event": "event"}, {}, "refuse"))
    assert resp["status"] == "ok" and not any(DRAFT_WARNING in w for w in resp["warnings"])
    audit = json.loads(next((tmp_path / "runs").rglob("audit.json")).read_text(encoding="utf-8"))
    sidecar = confirm.load(confirm.confirmations_path(cfg))
    assert audit["dataset"]["status"] == "confirmed"
    assert audit["dataset"]["recipe_hash"] == sidecar["surv"]["recipe_hash"]


def test_confirmation_may_list_several_hashes():
    """Shipped confirmations list one hash per platform where pixi.lock pins different package versions."""
    c = {"wine": {"recipe_hash": ["sha256:a", "sha256:b"]}, "lung": {"recipe_hash": "sha256:c"}}
    assert confirm.status(c, "wine", "sha256:b") == "confirmed"
    assert confirm.status(c, "wine", "sha256:z") == "draft" and confirm.changed_since_confirmed(c, "wine", "sha256:z")
    assert confirm.status(c, "lung", "sha256:c") == "confirmed"
    assert not confirm.changed_since_confirmed(c, "new", "sha256:c")
