"""Export round trip for one TK5 run (as tests/test_export_scripts.py does for
every golden test): prepare the dataset, run the job through the worker,
rebuild the data with the exported prep.py, run the exported script.R beside
it, and return (response, script result rows)."""

import asyncio
import json
from pathlib import Path

from statrails.paths import TOOLKITS_DIR, load_cards
from statrails.worker.client import Worker
from statrails.worker.datasets import prepare_dataset

from test_export_scripts import DATA_FILES, copy_data, job_for, run_prep, run_script


def export_round_trip(tmp: Path, tool_id: str, source: str, roles: dict, args: dict | None = None,
                      na_action: str = "refuse", na_options: dict | None = None, derive: dict | None = None):
    ds = prepare_dataset("tk5export", {"source": source, "derive": derive or {}}, cache_dir=tmp / "cache")
    card = load_cards(TOOLKITS_DIR)[tool_id]
    worker = Worker("ws://unused", "t", "test", {ds.id: ds}, TOOLKITS_DIR)
    test = {"roles": roles, "args": args or {}, "na_action": na_action,
            **({"na_options": na_options} if na_options is not None else {})}
    resp = asyncio.run(worker.run_job(job_for(card, test, ds.id, "ev_00000000000000aa")))["response"]
    assert resp["status"] == "ok" and resp.get("script") and resp.get("prep_script"), resp.get("message")
    data_dir = tmp / "data"
    data_dir.mkdir()
    (data_dir / "prep.py").write_text(resp["prep_script"], encoding="utf-8")
    prep = run_prep(data_dir / "prep.py")
    assert all((data_dir / n).exists() for n in DATA_FILES), getattr(prep, "stderr", "")[-2000:]
    run_dir = tmp / "run"
    run_dir.mkdir()
    copy_data(data_dir, run_dir)
    script = run_dir / "script.R"
    script.write_text(resp["script"], encoding="utf-8")
    proc = run_script(script, run_dir / "result.json")
    assert proc.returncode == 0, proc.stderr[-2000:]
    return resp, json.loads((run_dir / "result.json").read_text(encoding="utf-8"))
