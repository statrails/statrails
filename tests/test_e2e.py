"""End to end: `statrails server` and `statrails worker connect` as separate
processes, driven through the Python MCP client.

Covers Verification #6 (NA in time -> refused), #7 (km_median medians via
MCP across processes) and #14 (no row-level data on the WebSocket).
"""

import asyncio
import csv
import json
import os
import random
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml
from mcp import Client

from statrails.worker.datasets import DEFAULT_CONFIG

from conftest import run_r

TOKEN = "e2e-token"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def write_datasets_config(path: Path) -> Path:
    """The shipped lung + mgus2, plus lung_na_time: lung with time[1] set to NA."""
    config = yaml.safe_load(DEFAULT_CONFIG.read_text(encoding="utf-8"))
    # Only lung + mgus2: the row-leak check's array-length threshold is the smallest
    # served dataset, and the jobs here run on lung.
    config["datasets"] = {k: config["datasets"][k] for k in ("lung", "mgus2")}
    lung = config["datasets"]["lung"]
    config["datasets"]["lung_na_time"] = {
        **lung,
        "description": "lung with one time value set to NA (test fixture).",
        "derive": {"time": "replace(time, 1, NA)"},  # R, applied to the R source before the SQL steps
    }
    path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    return path


@pytest.fixture(scope="module")
def e2e(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("e2e")
    port = free_port()
    env = {
        **os.environ,
        "STATRAILS_HOME": str(tmp / "home"),
        "STATRAILS_TOKEN": TOKEN,
        "STATRAILS_WS_TRACE": str(tmp / "ws_trace.jsonl"),
        "PYTHONUNBUFFERED": "1",
    }
    env.pop("STATRAILS_CARDS", None)
    config = write_datasets_config(tmp / "datasets.yaml")
    server = subprocess.Popen(
        [sys.executable, "-m", "statrails.cli", "server", "--port", str(port), "--log-level", "warning"],
        env=env, stdout=open(tmp / "server.log", "w"), stderr=subprocess.STDOUT,
    )
    worker = subprocess.Popen(
        [sys.executable, "-m", "statrails.cli", "worker", "connect", "--server", f"ws://127.0.0.1:{port}/worker",
         "--token", TOKEN, "--name", "e2e-worker", "--datasets", str(config)],
        env=env, stdout=open(tmp / "worker.log", "w"), stderr=subprocess.STDOUT,
    )
    url = f"http://127.0.0.1:{port}/mcp"

    async def wait_ready():
        deadline = time.time() + 180
        while time.time() < deadline:
            try:
                async with Client(url) as client:
                    st = json.loads((await client.call_tool("check_status", {})).content[0].text)
                    if {d["id"] for d in st["datasets"]} >= {"lung", "mgus2", "lung_na_time"}:
                        return st
            except Exception:
                pass
            if server.poll() is not None or worker.poll() is not None:
                break
            await asyncio.sleep(1)
        raise RuntimeError(
            "server/worker did not come up.\nserver:\n" + (tmp / "server.log").read_text()
            + "\nworker:\n" + (tmp / "worker.log").read_text()
        )

    try:
        status = asyncio.run(wait_ready())
        yield {"url": url, "tmp": tmp, "status": status, "env": env}
    finally:
        for p in (worker, server):
            p.terminate()
        for p in (worker, server):
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()


def run_mcp(url, calls):
    async def go():
        out = []
        async with Client(url) as client:
            for tool, arguments in calls:
                res = await client.call_tool(tool, arguments)
                out.append(json.loads(res.content[0].text))
        return out

    return asyncio.run(go())


# Verification #7 --------------------------------------------------------------------


def test_km_median_by_sex_across_processes(e2e):
    (r,) = run_mcp(e2e["url"], [("run_tool", {
        "tool_id": "survival.km_median", "dataset_id": "lung",
        "roles": {"time": "time", "event": "event", "group": "sex"},
    })])
    assert r["status"] == "ok"
    assert {row["group"]: row["median"] for row in r["outputs"]} == {"Male": 270, "Female": 426}


def test_competing_risks_tool_runs_on_mgus2(e2e):
    (r,) = run_mcp(e2e["url"], [("run_tool", {
        "tool_id": "survival.cuminc_at_t", "dataset_id": "mgus2",
        "roles": {"time": "etime", "event_type": "event_type", "group": "sex"},
        "args": {"cause": "pcm", "times": [120]},
    })])
    assert r["status"] == "ok"
    est = {row["group"]: row["estimate"] for row in r["outputs"]}
    assert abs(est["F"] - 0.073886) < 1e-6 and abs(est["M"] - 0.055310) < 1e-6


# Verification #6 --------------------------------------------------------------------


def test_na_time_complete_case_refused(e2e):
    (r,) = run_mcp(e2e["url"], [("run_tool", {
        "tool_id": "survival.km_median", "dataset_id": "lung_na_time",
        "roles": {"time": "time", "event": "event", "group": "sex"},
        "na_action": "complete_case",
    })])
    assert r["status"] == "refused"
    assert r["n_missing"] == {"time": 1}


# Verification #14 -------------------------------------------------------------------


class TextTokens(list):
    """The numbers and quoted strings of a long text (an exported script, prep.py), in order."""

    @property
    def n_numeric(self) -> int:
        return sum(isinstance(x, float) for x in self)


def _lists(obj):
    if isinstance(obj, list):
        yield obj
        for x in obj:
            yield from _lists(x)
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from _lists(v)
    elif isinstance(obj, str) and len(obj) > 200:
        # Long text (an exported script, prep.py): its numbers and quoted strings, in order.
        yield TextTokens(float(n) if n else s for n, s in re.findall(r"(?<![\w.])(-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)(?![\w.])|['\"]([^'\"]*)['\"]", obj))


def _contains_run(haystack: list, needle: list) -> bool:
    n = len(needle)
    return any(haystack[i:i + n] == needle for i in range(len(haystack) - n + 1))


def test_websocket_messages_carry_no_row_level_data(e2e, tmp_path):
    # Exercise every message type first: hello happened at connect; add jobs + results.
    run_mcp(e2e["url"], [
        ("run_tool", {"tool_id": "survival.logrank", "dataset_id": "lung",
                      "roles": {"time": "time", "event": "event", "group": "sex"}}),
        ("run_tool", {"tool_id": "survival.km_survival_at_t", "dataset_id": "lung",
                      "roles": {"time": "time", "event": "event"}, "args": {"times": [90, 180, 365]}}),
    ])
    trace = [json.loads(line) for line in (e2e["tmp"] / "ws_trace.jsonl").read_text(encoding="utf-8").splitlines()]
    kinds = {t["message"].get("type") for t in trace}
    assert {"hello", "welcome", "job", "result"} <= kinds
    # #28: exported scripts travel in result messages, so they are checked too.
    assert any((t["message"].get("response") or {}).get("script") for t in trace if t["message"].get("type") == "result")

    n_rows = {d["id"]: d["n_rows"] for d in e2e["status"]["datasets"]}
    min_rows = min(n_rows.values())

    # Per-row values of lung, dumped from the worker's own prepared parquet.
    csv_path = tmp_path / "lung.csv"
    parquet = Path(e2e["env"]["STATRAILS_HOME"]) / "cache" / "lung" / "data.parquet"
    proc = run_r("a <- commandArgs(TRUE); write.csv(arrow::read_parquet(a[1]), a[2], row.names = FALSE)",
                 [str(parquet), str(csv_path)], home=tmp_path, expr=True)
    assert proc.returncode == 0, proc.stderr
    with csv_path.open(newline="") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == n_rows["lung"]

    def as_value(s):
        try:
            return float(s)
        except ValueError:
            return s

    columns = {name: [as_value(r[name]) for r in rows] for name in rows[0]}

    problems = [p for t in trace for p in find_leaks(t["message"], columns, min_rows)]
    assert not problems, problems

    # The detector itself must catch a planted leak (guards against a vacuous pass).
    planted = {"type": "result", "response": {"outputs": [{"x": columns["time"][10:40]}]}}
    # #28: and one inside an exported script's text.
    leak = "x <- c(" + ", ".join(f"{v:g}" for v in columns["time"][10:40]) + ")\n"
    planted_script = {"type": "result", "response": {"script": "# exported\n" + "y <- 1\n" * 40 + leak}}
    assert find_leaks(planted_script, columns, min_rows)
    assert find_leaks(planted, columns, min_rows)
    assert find_leaks({"type": "result", "v": list(range(min_rows))}, columns, min_rows)
    # Shuffled and sorted copies of a whole column inside a script: no 5 consecutive values match, so only the
    # length check on the text's numeric tokens can flag them (the template's quoted strings are not counted).
    rng = random.Random(0)
    for name, order in (("shuffled", rng.sample(columns["time"], len(columns["time"]))), ("sorted", sorted(columns["time"]))):
        text = "# exported\n" + "y <- 1\n" * 40 + "x <- c(" + ", ".join(f"{v:g}" for v in order) + ")\n"
        flagged = find_leaks({"type": "result", "response": {"script": text}}, columns, min_rows)
        assert any("numeric tokens" in p for p in flagged), (name, flagged)
    # Template-like text with many quoted strings and few numbers is not an array of rows.
    template = "# exported\n" + "y <- 1\n" * 40 + "".join(f"f{i} <- g('a{i}', 'b{i}')\n" for i in range(min_rows))
    assert not find_leaks({"type": "result", "response": {"prep_script": template}}, columns, min_rows)


def find_leaks(message: dict, columns: dict[str, list], min_rows: int) -> list[str]:
    """Arrays as long as a dataset, or runs of 5 consecutive per-row values of a column.

    JSON arrays count every element. For the tokens of a long text (exported script.R / prep.py, which are
    template code with many quoted strings) only numeric tokens count towards the dataset-length check; the
    5-consecutive-values check still sees all tokens.
    """
    problems = []
    kind = message.get("type")
    for lst in _lists(message):
        if isinstance(lst, TextTokens):
            if lst.n_numeric >= min_rows:
                problems.append(f"{lst.n_numeric} numeric tokens in a text in a {kind} message")
        elif len(lst) >= min_rows:
            problems.append(f"array of length {len(lst)} in a {kind} message")
        values = [float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else x for x in lst]
        for name, col in columns.items():
            for start in range(0, len(col) - 5, 5):
                window = col[start:start + 5]
                if len(set(map(str, window))) > 1 and _contains_run(values, window):
                    problems.append(f"per-row values of '{name}' in a {kind} message")
                    break
    return problems
