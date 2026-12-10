"""End-to-end data registration (data registration plan M5: #26, #33).

A labelled XPT and a wide CSV go through `statrails data init`, hand-written
steps and roles, `data check` and `data confirm`; a worker serves them to an
in-process server; km_median runs on the OS view and paired_mean_difference
on the pivoted view; each export (prep.py + script.R, and script.R on
`data export` output) reproduces the run's outputs.
"""

from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path

import polars as pl
import pyreadstat
import pytest

from statrails.cli import main
from statrails.worker.datasets import prepare_all

from test_e2e import find_leaks
from test_export_scripts import compare, run_prep, run_script
from test_server_inprocess import call, stack

ADTTE_STEPS = """    serve: false
  os:
    from: adtte
    description: Overall survival
    steps:
      - filter: "PARAMCD = 'OS'"
      - derive: {event: "1 - CNSR", time_months: "AVAL / 30.4375"}
      - levels: {TRT01P: [Placebo, Drug]}
    labels: {time_months: "Months to death or censoring"}
    column_roles: {subject_id: USUBJID, time: time_months, event: event}
"""

WIDE_STEPS = """    serve: false
  fev_long:
    from: wide
    steps:
      - pivot_longer: {columns: "FEV1_*", names_to: visit, values_to: FEV1, names_pattern: 'FEV1_(V\\d+)'}
      - levels: {visit: [V1, V2]}
    column_roles: {subject_id: SUBJ, visit: visit}
"""


def make_sources(d: Path) -> None:
    n = 30
    trt = ["Drug" if i % 2 else "Placebo" for i in range(n)]
    os_aval = [float(20 + (i * 37) % 400) for i in range(n)]
    os_cnsr = [float(i % 3 == 0) for i in range(n)]
    pyreadstat.write_xport(pl.DataFrame({
        "USUBJID": [f"S{i:03d}" for i in range(n)] * 2,
        "PARAMCD": ["OS"] * n + ["PFS"] * n,
        "AVAL": os_aval + [a / 2 for a in os_aval],
        "CNSR": os_cnsr + [0.0] * n,
        "TRT01P": trt * 2,
    }), str(d / "adtte.xpt"), column_labels=["Subject", "Parameter code", "Analysis value (days)",
                                              "Censored (1) or event (0)", "Planned treatment"])
    rows = ["SUBJ,FEV1_V1,FEV1_V2"] + [f"P{i:02d},{2 + (i % 7) / 10},{2.1 + (i % 5) / 8}" for i in range(24)]
    (d / "wide.csv").write_text("\n".join(rows) + "\n", encoding="utf-8")


def init(cfg: Path, src: Path, extra: str) -> None:
    assert main(["data", "init", str(src), "--datasets", str(cfg)]) == 0
    cfg.write_text(cfg.read_text(encoding="utf-8") + extra, encoding="utf-8")


@pytest.fixture(scope="module")
def registered(tmp_path_factory):
    d = tmp_path_factory.mktemp("reg")
    make_sources(d)
    cfg = d / "datasets.yaml"
    mp = pytest.MonkeyPatch()
    mp.setenv("STATRAILS_HOME", str(d / "home"))
    try:
        init(cfg, d / "adtte.xpt", ADTTE_STEPS)
        init(cfg, d / "wide.csv", WIDE_STEPS)
        assert main(["data", "check", "--datasets", str(cfg)]) == 0
        for ds_id in ("os", "fev_long"):
            assert main(["data", "confirm", ds_id, "--by", "tester", "--datasets", str(cfg)]) == 0
        prepared = prepare_all(cfg, d / "home" / "cache")
        export_dir = d / "r_only"
        assert main(["data", "export", "os", str(export_dir), "--datasets", str(cfg)]) == 0
    finally:
        mp.undo()
    return d, prepared, export_dir


def test_registered_views_run_and_export(registered, tmp_path):
    """#26 (both views ok through server + worker) and the two-part export."""
    d, prepared, export_dir = registered
    assert set(prepared) == {"os", "fev_long"}
    assert {p.metadata["status"] for p in prepared.values()} == {"confirmed"}

    async def go():
        async with stack(tmp_path, prepared) as (client, _):
            status = await call(client, "check_status")
            km = await call(client, "run_tool", tool_id="survival.km_median", dataset_id="os",
                            roles={"time": "time_months", "event": "event", "group": "TRT01P"})
            paired = await call(client, "run_tool", tool_id="continuous.paired_mean_difference",
                                dataset_id="fev_long", roles={"outcome": "FEV1", "subject_id": "SUBJ", "visit": "visit"})
            out = {"status": status, "km": km, "paired": paired}
            for k in ("km", "paired"):
                if out[k].get("status") == "ok":
                    out[k + "_export"] = await call(client, "export_run", run_id=out[k]["run_id"])
            return out

    out = asyncio.run(go())
    assert {x["id"]: x["status"] for x in out["status"]["datasets"]} == {"os": "confirmed", "fev_long": "confirmed"}
    for k, source in (("km", "adtte.xpt"), ("paired", "wide.csv")):
        assert out[k]["status"] == "ok", out[k]
        assert out[k]["dataset_status"] == "confirmed"
        exp = out[k + "_export"]
        assert exp["audit"]["dataset"]["status"] == "confirmed"
        run_dir = tmp_path / k
        run_dir.mkdir()
        (run_dir / "prep.py").write_text(exp["prep_script"], encoding="utf-8")
        (run_dir / "script.R").write_text(exp["script"], encoding="utf-8")
        proc = run_prep(run_dir / "prep.py", str(d / source))
        assert proc.returncode == 0, proc.stderr[-2000:]
        proc = run_script(run_dir / "script.R", run_dir / "result.json")
        assert proc.returncode == 0, proc.stderr[-2000:]
        got = json.loads((run_dir / "result.json").read_text(encoding="utf-8"))
        assert compare(got, exp["audit"]["result"]["outputs"]) == [], k

    # #33: the R-only route, script.R beside `statrails data export` output.
    r_only = tmp_path / "r_only"
    shutil.copytree(export_dir, r_only)
    (r_only / "script.R").write_text(out["km_export"]["script"], encoding="utf-8")
    proc = run_script(r_only / "script.R", r_only / "result.json")
    assert proc.returncode == 0, proc.stderr[-2000:]
    got = json.loads((r_only / "result.json").read_text(encoding="utf-8"))
    assert compare(got, out["km_export"]["audit"]["result"]["outputs"]) == []


def test_profile_through_server_and_worker_leaks_no_rows(prepared, tmp_path, monkeypatch):
    """profile_dataset plan #8: a draft XPT and the shipped lung, with the leak
    detector run on every traced message."""
    make_sources(tmp_path)
    cfg = tmp_path / "datasets.yaml"
    monkeypatch.setenv("STATRAILS_HOME", str(tmp_path / "home"))
    assert main(["data", "init", str(tmp_path / "adtte.xpt"), "--datasets", str(cfg)]) == 0
    served = {**prepare_all(cfg, tmp_path / "home" / "cache"), "lung": prepared["lung"]}

    async def go():
        async with stack(tmp_path, served) as (client, srv):
            out = {}
            for ds_id in served:
                srv.registry.trace_path = tmp_path / f"{ds_id}.jsonl"
                out[ds_id] = await call(client, "profile_dataset", dataset_id=ds_id)
            return out

    out = asyncio.run(go())
    for ds_id, p in served.items():
        assert out[ds_id]["status"] == "ok", out[ds_id]
        trace = [json.loads(line) for line in (tmp_path / f"{ds_id}.jsonl").read_text(encoding="utf-8").splitlines()]
        assert {t["message"]["type"] for t in trace} == {"profile", "result"}
        df = pl.read_parquet(p.data_path)
        columns = {c: [float(v) if isinstance(v, int) else v for v in df[c].to_list()] for c in df.columns}
        assert [x for t in trace for x in find_leaks(t["message"], columns, df.height)] == []
    draft = out["adtte"]
    assert draft["dataset_status"] == "draft" and draft["review"]
    kinds = {f["kind"] for f in draft["findings"]}
    assert {"role_suggestion", "event_coding", "duplicate_subject", "inferred_levels"} <= kinds
    assert "S00" not in json.dumps(draft)  # no subject id
