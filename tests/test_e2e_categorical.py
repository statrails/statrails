"""End to end for the categorical toolkit (TK3 M7): `statrails server` and
`statrails worker connect` as separate processes, driven through the Python
MCP client, on the shipped birthwt (binary), quine (count) and wine (ordinal)
datasets.

Per outcome type: search_tools with the outcome as endpoint finds the tool,
run_tool returns status ok, export_run returns the audit card, and the
exported script recomputes the outputs from the source data.
"""

import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml
from mcp import Client

from statrails.worker.datasets import DEFAULT_CONFIG

from test_e2e import TOKEN, free_port, run_mcp
from test_export_scripts import compare, run_prep, run_script

DATASETS = ("birthwt", "quine", "wine")

CASES = {
    "binary": {
        "dataset": "birthwt",
        "query": "Difference in the risk of low birth weight between smokers and non-smokers",
        "endpoint": ["low"],
        "tool_id": "categorical.risk_difference",
        "roles": {"outcome": "low", "group": "smoke"},
        "args": {},
    },
    "count": {
        "dataset": "quine",
        "query": "Rate ratio of days absent by ethnicity adjusted for sex, age and learner status, "
                 "allowing for overdispersion",
        "endpoint": ["Days"],
        "tool_id": "categorical.negbin_rate_ratio_adjusted",
        "roles": {"outcome": "Days", "exposure": "Eth", "covariate": ["Sex", "Age", "Lrn"]},
        "args": {"ci": "wald"},
    },
    "ordinal": {
        "dataset": "wine",
        "query": "Proportional odds model for bitterness rating by temperature, adjusting for skin contact",
        "endpoint": ["rating"],
        "tool_id": "categorical.proportional_odds_or_adjusted",
        "roles": {"outcome": "rating", "exposure": "temp", "covariate": "contact"},
        "args": {},
    },
}


@pytest.fixture(scope="module")
def stack(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("e2e_categorical")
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
         "--token", TOKEN, "--name", "e2e-categorical", "--datasets", str(tmp / "datasets.yaml")],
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
    """Per outcome type: the search, run and export responses, in one MCP session each."""
    out = {}
    for kind, c in CASES.items():
        search, run = run_mcp(stack["url"], [
            ("search_tools", {"query": c["query"], "dataset_id": c["dataset"], "endpoint_columns": c["endpoint"]}),
            ("run_tool", {"tool_id": c["tool_id"], "dataset_id": c["dataset"], "roles": c["roles"], "args": c["args"]}),
        ])
        (export,) = run_mcp(stack["url"], [("export_run", {"run_id": run.get("run_id", "missing")})])
        out[kind] = {"search": search, "run": run, "export": export}
    return out


@pytest.mark.parametrize("kind", list(CASES))
def test_search_with_endpoint_finds_the_tool(runs, kind):
    search = runs[kind]["search"]
    assert search["status"] == "ok", search
    ids = [r["id"] for r in search["results"]]
    assert CASES[kind]["tool_id"] in ids[:3], ids
    assert all(i.startswith("categorical.") for i in ids[:1]), ids


@pytest.mark.parametrize("kind", list(CASES))
def test_run_tool_ok_with_audit_card(runs, kind):
    run, export = runs[kind]["run"], runs[kind]["export"]
    assert run["status"] == "ok", run
    assert export["status"] == "ok", export
    audit = export["audit"]
    assert audit["tool"]["id"] == CASES[kind]["tool_id"]
    assert audit["dataset"]["id"] == CASES[kind]["dataset"]
    assert audit["result"]["status"] == "ok" and audit["result"]["outputs"] == run["outputs"]
    assert audit["implementation"]["verified"] and audit["implementation"]["calls"]
    assert export["script"], export


def test_binary_risk_difference_matches_hosmer_lemeshow(runs):
    (row,) = runs["binary"]["run"]["outputs"]
    assert (row["comparison"], row["reference"]) == ("yes", "no")
    assert (row["events_comparison"], row["n_comparison"]) == (30, 74)
    assert (row["events_reference"], row["n_reference"]) == (29, 115)
    assert row["p_comparison"] - row["p_reference"] == pytest.approx(30 / 74 - 29 / 115, abs=1e-12)
    # SCAS (the default): the point estimate is bias-corrected, close to the crude difference.
    assert row["estimate"] == pytest.approx(30 / 74 - 29 / 115, abs=1e-3)
    assert row["lcl"] < row["estimate"] < row["ucl"]


def test_count_negbin_matches_its_golden(runs):
    rows = {r["term"]: r for r in runs["count"]["run"]["outputs"]}
    assert rows["EthN"]["is_exposure"]
    assert rows["EthN"]["coef"] == pytest.approx(-0.56938253663, abs=1e-4)
    assert rows["EthN"]["theta"] == pytest.approx(1.274887547, abs=1e-4)


def test_ordinal_matches_christensen(runs):
    rows = {r["term"]: r for r in runs["ordinal"]["run"]["outputs"]}
    assert rows["tempwarm"]["coef"] == pytest.approx(2.5031, abs=5e-5)
    assert rows["contactyes"]["coef"] == pytest.approx(1.5278, abs=5e-5)


@pytest.mark.parametrize("kind", list(CASES))
def test_exported_script_reproduces_the_outputs(runs, kind, tmp_path):
    # Two-part export: prep.py rebuilds data.parquet + contract.json, then script.R.
    (tmp_path / "prep.py").write_text(runs[kind]["export"]["prep_script"], encoding="utf-8")
    proc = run_prep(tmp_path / "prep.py")
    assert proc.returncode == 0, proc.stderr[-3000:]
    script = tmp_path / "script.R"
    script.write_text(runs[kind]["export"]["script"], encoding="utf-8")
    proc = run_script(script, tmp_path / "result.json")
    assert proc.returncode == 0, proc.stderr[-3000:]
    got = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    assert not compare(got, runs[kind]["run"]["outputs"])
