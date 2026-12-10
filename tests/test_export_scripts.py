"""Exported (L2) scripts (Verification #22-#27).

#23: for every golden test whose expected status is ok, the dataset + derive
go through prepare_dataset into a temp cache, the request goes through the
worker, and the exported script, run in a fresh isolated process from an
empty directory, reproduces the run's outputs within the golden harness rule
|got - want| <= tol * max(1, |want|), tol = 1e-10.
"""

import asyncio
import json
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from statrails.paths import REPO_ROOT, TOOLKITS_DIR, load_cards
from statrails.worker.client import Worker
from statrails.worker.datasets import prepare_dataset
from statrails.worker.runtimes import r_runtime

from test_server_inprocess import LUNG_SEX, call, stack

TOL = 1e-10

# Runs a script in this process's session and writes `result` as JSON.
DRIVER = (
    "a <- commandArgs(TRUE); e <- new.env(); cat('collation before script:', Sys.getlocale('LC_COLLATE'), '\\n'); "
    "sys.source(a[1], envir = e); "
    "jsonlite::write_json(e$result, a[2], digits = NA, na = 'null', dataframe = 'rows', auto_unbox = TRUE)"
)


def golden_ok_tests() -> list[tuple[str, dict, dict]]:
    out = []
    for card in load_cards(TOOLKITS_DIR).values():
        for test in card["golden_tests"]:
            expected = test["expected"]
            if isinstance(expected, dict) and expected.get("status", "ok") != "ok":
                continue
            out.append((card["id"], card, test))
    return out


def job_for(card: dict, test: dict, ds_id: str, run_id: str) -> dict:
    return {"type": "job", "job_id": run_id, "run_id": run_id, "tool_id": card["id"], "card_version": card["version"],
            "dataset_id": ds_id, "roles": test["roles"], "args": test.get("args") or {},
            "na_action": test.get("na_action", "refuse")}


def run_script(script: Path, out_json: Path, env_extra: dict | None = None, plain_pixi: bool = False):
    """Run `script` from its (otherwise empty) directory: by default exactly as
    the worker launches R; with plain_pixi, as `pixi run Rscript` would."""
    if plain_pixi:
        argv = ["pixi", "run", "--manifest-path", str(REPO_ROOT / "pixi.toml"), "Rscript", "-e", DRIVER,
                str(script), str(out_json)]
        env = {**os.environ, **(env_extra or {})}
        return subprocess.run(argv, env=env, cwd=script.parent, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=300)
    spec = r_runtime().launch_spec_expr(DRIVER, [str(script), str(out_json)], home=script.parent)
    return subprocess.run(spec.argv, env=spec.env, cwd=spec.cwd, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=300)


def compare(got: list[dict], want: list[dict]) -> list[str]:
    problems = []
    if len(got) != len(want):
        return [f"{len(got)} rows, want {len(want)}"]
    for i, (g, w) in enumerate(zip(got, want)):
        if list(g) != list(w):
            problems.append(f"row {i}: columns {list(g)} != {list(w)}")
            continue
        for k, wv in w.items():
            gv = g[k]
            if isinstance(wv, (int, float)) and not isinstance(wv, bool) and isinstance(gv, (int, float)):
                if abs(gv - wv) > TOL * max(1.0, abs(wv)):
                    problems.append(f"row {i} {k}: {gv!r} != {wv!r}")
            elif gv != wv:
                problems.append(f"row {i} {k}: {gv!r} != {wv!r}")
    return problems


@pytest.fixture(scope="module")
def exported(tmp_path_factory):
    """Every ok golden test: prepared data, worker response, script and its result."""
    tmp = tmp_path_factory.mktemp("export")
    tests = golden_ok_tests()
    prepared, cases = {}, []
    for i, (tool_id, card, test) in enumerate(tests):
        key = json.dumps([test["dataset"], test.get("derive") or {}], sort_keys=True)
        if key not in prepared:
            ds_id = f"golden{len(prepared)}"
            # No column_roles: the golden roles are bound per request.
            prepared[key] = prepare_dataset(ds_id, {"source": test["dataset"], "derive": test.get("derive") or {}},
                                            cache_dir=tmp / "cache")
        cases.append({"i": i, "name": f"{tool_id} :: {test['name']}", "card": card, "test": test, "ds": prepared[key]})
    worker = Worker("ws://unused", "t", "test", {d.id: d for d in prepared.values()}, TOOLKITS_DIR)

    # At most 4 R processes at once (as for the scripts below): one per golden
    # test at once exhausts memory as the number of cards grows, and jobs time out.
    limit = asyncio.Semaphore(4)

    async def one(c):
        async with limit:
            return await worker.run_job(job_for(c["card"], c["test"], c["ds"].id, f"ev_{c['i']:016x}"))

    async def run_all():
        return await asyncio.gather(*[one(c) for c in cases])

    for c, result in zip(cases, asyncio.run(run_all())):
        c["response"] = result["response"]
        d = tmp / f"case{c['i']}"
        d.mkdir()
        c["script_path"] = d / "script.R"
        c["script_path"].write_text(c["response"].get("script") or "", encoding="utf-8")

    def go(c):
        c["proc"] = run_script(c["script_path"], c["script_path"].parent / "result.json")
        out = c["script_path"].parent / "result.json"
        c["result"] = json.loads(out.read_text(encoding="utf-8")) if out.exists() else None

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(go, cases))
    return cases


def test_every_ok_golden_script_reproduces_its_outputs(exported):
    """#23."""
    assert len(exported) >= 20
    failures = {}
    for c in exported:
        r = c["response"]
        if r["status"] != "ok" or not r.get("script"):
            failures[c["name"]] = f"run status {r['status']}: {r.get('message')}; script: {bool(r.get('script'))}"
            continue
        if c["proc"].returncode != 0:
            failures[c["name"]] = "script failed: " + c["proc"].stderr[-1500:]
            continue
        problems = compare(c["result"], r["outputs"])
        if problems:
            failures[c["name"]] = problems[:5]
    assert not failures, json.dumps(failures, indent=1)


def test_scripts_are_standalone(exported):
    """#26: no source() and no path inside the repo."""
    repo = {str(REPO_ROOT), REPO_ROOT.as_posix(), str(REPO_ROOT).replace("\\", "\\\\")}
    for c in exported:
        script = c["response"]["script"]
        assert "source(" not in script, c["name"]
        assert not any(p in script for p in repo), c["name"]
        assert f"# run:       ev_{c['i']:016x}" in script


def _one(exported, tool_id="survival.km_median") -> dict:
    return next(c for c in exported if c["card"]["id"] == tool_id and c["response"]["status"] == "ok")


def _run_edited(case: dict, tmp_path: Path, old: str, new: str) -> subprocess.CompletedProcess:
    script = case["response"]["script"]
    assert old in script
    path = tmp_path / "script.R"
    path.write_text(script.replace(old, new, 1), encoding="utf-8")
    return run_script(path, tmp_path / "result.json")


def test_version_mismatch_stops(exported, tmp_path):
    """#25."""
    proc = _run_edited(_one(exported), tmp_path, 'survival = "3.8.6"', 'survival = "3.8.5"')
    assert proc.returncode != 0
    assert "Version mismatch with the run: survival 3.8.6 (the run used 3.8.5)" in proc.stderr
    assert not (tmp_path / "result.json").exists()


def test_altered_derive_line_stops_on_hash(exported, tmp_path):
    """#27 (a derive step changed)."""
    proc = _run_edited(_one(exported), tmp_path, "quote(status == 2)", "quote(status >= 2)")
    # status is 1/2, so >= 2 gives the same values: the hash must still match.
    assert proc.returncode == 0, proc.stderr
    proc = _run_edited(_one(exported), tmp_path, "quote(status == 2)", "quote(status == 1)")
    assert proc.returncode != 0 and "Data hash mismatch" in proc.stderr


def test_modified_source_stops_on_hash(exported, tmp_path):
    """#27 (the source object changed before the hash check)."""
    line = "data <- as.data.frame(survival::lung)\n"
    proc = _run_edited(_one(exported), tmp_path, line, line + "data$age[1] <- data$age[1] + 1\n")
    assert proc.returncode != 0 and "Data hash mismatch" in proc.stderr


def test_mixed_case_group_under_plain_pixi_and_non_c_collation(tmp_path):
    """#24: a character group with mixed case; the script run with plain
    `pixi run Rscript` under a non-C collation gives the run's outputs."""
    ds = prepare_dataset("lung_mixed", {
        "source": "survival::lung",
        "derive": {"event": "as.integer(status == 2)", "sex2": "c('Male', 'female')[sex]"},
    }, cache_dir=tmp_path / "cache")
    worker = Worker("ws://unused", "t", "test", {"lung_mixed": ds}, TOOLKITS_DIR)
    job = {"type": "job", "job_id": "j", "run_id": "ev_00000000000000aa", "tool_id": "survival.km_median",
           "card_version": "0.1.0", "dataset_id": "lung_mixed",
           "roles": {"time": "time", "event": "event", "group": "sex2"}, "args": {}, "na_action": "refuse"}
    resp = asyncio.run(worker.run_job(job))["response"]
    assert resp["status"] == "ok"
    assert [o["group"] for o in resp["outputs"]] == ["Male", "female"]
    assert 'levels = c("Male", "female")' in resp["script"]
    d = tmp_path / "plain"
    d.mkdir()
    (d / "script.R").write_text(resp["script"], encoding="utf-8")
    collation = {"LC_COLLATE": "English_United States.utf8"} if os.name == "nt" else {"LC_ALL": "en_US.UTF-8"}
    proc = run_script(d / "script.R", d / "result.json", env_extra=collation, plain_pixi=True)
    assert proc.returncode == 0, proc.stderr[-2000:]
    assert "collation before script: C" not in proc.stdout  # really a non-C collation
    assert compare(json.loads((d / "result.json").read_text(encoding="utf-8")), resp["outputs"]) == []


def test_export_run_returns_the_script_but_run_tool_does_not(tmp_path, prepared):
    """#22."""
    async def go():
        async with stack(tmp_path, prepared) as (client, srv):
            ran = await call(client, "run_tool", tool_id="survival.km_median", dataset_id="lung", roles=LUNG_SEX)
            exported = await call(client, "export_run", run_id=ran["run_id"])
            return ran, exported

    ran, exported = asyncio.run(go())
    assert ran["status"] == "ok"
    assert "script" not in ran and "survfit(" not in json.dumps(ran)
    assert exported["status"] == "ok" and exported["audit"]["run_id"] == ran["run_id"]
    assert "survfit(" in exported["script"] and f"# run:       {ran['run_id']}" in exported["script"]
    stored = Path(exported["paths"]["script"]).read_text(encoding="utf-8")
    assert stored == exported["script"]
