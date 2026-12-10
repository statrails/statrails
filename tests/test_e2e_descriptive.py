"""End to end for the descriptive toolkit (TK4 M6): `statrails server` and
`statrails worker connect` as separate processes, driven through the Python
MCP client, on the shipped birthwt, lung, fev and fev_shift datasets.

Per run: run_tool returns status ok, export_run returns the audit card and a
script. A few runs check numbers against their golden references, and the
composed and available_case runs' exported scripts recompute the outputs.
"""

import asyncio
import json
import os
import subprocess
import sys
import time

import pytest
import yaml
from mcp import Client

from statrails.worker.datasets import DEFAULT_CONFIG

from test_e2e import TOKEN, free_port, run_mcp
from test_export_scripts import compare, run_prep, run_script

DATASETS = ("birthwt", "lung", "fev", "fev_shift")

CASES = {
    "summary_continuous": ("birthwt", "descriptive.summary_continuous", {"variable": ["age", "lwt"], "group": "smoke"}, {}, None),
    "summary_categorical": ("birthwt", "descriptive.summary_categorical", {"variable": "race", "group": "smoke"}, {}, None),
    "correlation": ("birthwt", "descriptive.correlation", {"variable": ["age", "lwt"]}, {}, None),
    "smd": ("birthwt", "descriptive.standardized_mean_difference", {"variable": ["age", "race", "ht"], "group": "smoke"}, {}, None),
    "shift_table": ("fev_shift", "descriptive.shift_table", {"subject_id": "USUBJID", "visit": "AVISIT", "outcome": "FEV1_CAT", "group": "ARMCD"},
                    {"levels": ["VIS1", "VIS4"]}, "complete_case"),
    "oneway_anova": ("birthwt", "continuous.oneway_anova", {"outcome": "age", "group": "race"}, {}, None),
    "kruskal_wallis": ("birthwt", "continuous.kruskal_wallis", {"outcome": "age", "group": "race"}, {}, None),
    "fev_by_visit": ("fev", "descriptive.summary_continuous", {"variable": "FEV1", "group": "ARMCD", "visit": "AVISIT"}, {},
                     "available_case"),
    "table1_smoke": ("birthwt", "descriptive.baseline_characteristics",
                     {"variable": ["age", "lwt", "race", "ht", "low"], "group": "smoke"},
                     {"p_values": "parametric", "smd": True}, None),
    "table1_race": ("birthwt", "descriptive.baseline_characteristics", {"variable": ["age", "lwt", "smoke"], "group": "race"},
                    {"p_values": "parametric"}, None),
    "lung_available_case": ("lung", "descriptive.baseline_characteristics", {"variable": ["wt.loss", "age"], "group": "sex"},
                            {"p_values": "parametric", "continuous_stats": "mean_sd", "overall": False}, "available_case"),
}
REPRODUCE = ("table1_smoke", "lung_available_case", "shift_table")


@pytest.fixture(scope="module")
def stack(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("e2e_descriptive")
    port = free_port()
    env = {**os.environ, "STATRAILS_HOME": str(tmp / "home"), "STATRAILS_TOKEN": TOKEN, "PYTHONUNBUFFERED": "1"}
    env.pop("STATRAILS_CARDS", None)
    config = yaml.safe_load(DEFAULT_CONFIG.read_text(encoding="utf-8"))
    config["datasets"] = {k: config["datasets"][k] for k in DATASETS}
    (tmp / "datasets.yaml").write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    server = subprocess.Popen(
        [sys.executable, "-m", "statrails.cli", "server", "--port", str(port), "--log-level", "warning"],
        env=env, stdout=open(tmp / "server.log", "w"), stderr=subprocess.STDOUT,
    )
    worker = subprocess.Popen(
        [sys.executable, "-m", "statrails.cli", "worker", "connect", "--server", f"ws://127.0.0.1:{port}/worker",
         "--token", TOKEN, "--name", "e2e-descriptive", "--datasets", str(tmp / "datasets.yaml")],
        env=env, stdout=open(tmp / "worker.log", "w"), stderr=subprocess.STDOUT,
    )
    url = f"http://127.0.0.1:{port}/mcp"

    async def wait_ready():
        deadline = time.time() + 240
        while time.time() < deadline:
            try:
                async with Client(url) as client:
                    st = json.loads((await client.call_tool("check_status", {})).content[0].text)
                    if {d["id"] for d in st["datasets"]} >= set(DATASETS):
                        return st
            except Exception:
                pass
            if server.poll() is not None or worker.poll() is not None:
                break
            await asyncio.sleep(1)
        raise RuntimeError("server/worker did not come up.\nserver:\n" + (tmp / "server.log").read_text()
                           + "\nworker:\n" + (tmp / "worker.log").read_text())

    try:
        asyncio.run(wait_ready())
        yield {"url": url, "tmp": tmp}
    finally:
        for p in (worker, server):
            p.terminate()
        for p in (worker, server):
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()


@pytest.fixture(scope="module")
def runs(stack):
    out = {}
    for name, (ds, tool, roles, args, na_action) in CASES.items():
        call = {"tool_id": tool, "dataset_id": ds, "roles": roles, "args": args}
        if na_action:
            call["na_action"] = na_action
        (run,) = run_mcp(stack["url"], [("run_tool", call)])
        (export,) = run_mcp(stack["url"], [("export_run", {"run_id": run.get("run_id", "missing")})])
        out[name] = {"run": run, "export": export}
    return out


@pytest.mark.parametrize("name", list(CASES))
def test_run_ok_with_audit_card_and_script(runs, name):
    run, export = runs[name]["run"], runs[name]["export"]
    assert run["status"] == "ok", run
    assert export["status"] == "ok", export
    audit = export["audit"]
    assert audit["tool"]["id"] == CASES[name][1]
    assert audit["dataset"]["id"] == CASES[name][0]
    assert audit["result"]["outputs"] == run["outputs"]
    assert audit["implementation"]["verified"]
    assert export["script"], export


def rows(run, **match):
    return [r for r in run["outputs"] if all(r.get(k) == v for k, v in match.items())]


def test_table1_matches_tableone(runs):
    run = runs["table1_smoke"]["run"]
    (age,) = rows(run, variable="age", group="no", stat="mean (SD)")
    assert age["mean"] == pytest.approx(23.4260869565217, abs=1e-10)
    assert age["p_value"] == pytest.approx(0.537638921712162, abs=1e-10)
    (race,) = rows(run, variable="race", group="yes", level="other")
    assert race["count"] == 12 and race["p_value"] == pytest.approx(1.86528867155838e-05, rel=1e-8)
    subs = {s["tool_id"] for s in runs["table1_smoke"]["export"]["audit"]["implementation"]["subtools"]}
    assert {"descriptive.summary_continuous", "continuous.mean_difference",
            "categorical.association_test", "descriptive.standardized_mean_difference"} <= subs


def test_lung_available_case_counts(runs):
    run = runs["lung_available_case"]["run"]
    (wt,) = rows(run, variable="wt.loss", group="Male")
    assert wt["mean"] == pytest.approx(11.21875, abs=1e-10)
    assert (wt["p_n_used"], wt["p_n_dropped"]) == (214, 14)


def test_anova_and_kruskal_match_goldens(runs):
    assert runs["oneway_anova"]["run"]["outputs"][0]["p_value"] == pytest.approx(0.0202176912891582, abs=1e-10)
    assert runs["kruskal_wallis"]["run"]["outputs"][0]["p_value"] == pytest.approx(0.026629704084574, abs=1e-10)


def test_fev_summary_is_by_visit(runs):
    out = runs["fev_by_visit"]["run"]["outputs"]
    assert {r["visit"] for r in out} >= {"VIS1", "VIS4"}


@pytest.mark.parametrize("name", REPRODUCE)
def test_exported_script_reproduces_the_outputs(runs, name, tmp_path):
    (tmp_path / "prep.py").write_text(runs[name]["export"]["prep_script"], encoding="utf-8")
    proc = run_prep(tmp_path / "prep.py")
    assert proc.returncode == 0, proc.stderr[-3000:]
    script = tmp_path / "script.R"
    script.write_text(runs[name]["export"]["script"], encoding="utf-8")
    proc = run_script(script, tmp_path / "result.json")
    assert proc.returncode == 0, proc.stderr[-3000:]
    got = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    assert not compare(got, runs[name]["run"]["outputs"])
