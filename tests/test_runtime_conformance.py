"""The isolation contract, checked for every registered runtime.

Every check launches through the runtime's own launch_spec(), which is what
jobs and dataset preparation use. Verification #4-#11 (the label part of #8,
through prepare_dataset -> metadata -> hello, is in test_metadata_scaling.py).
"""

import asyncio
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from statrails.paths import TOOLKITS_DIR
from statrails.worker.client import Worker
from statrails.worker.datasets import load_config, prepare_dataset
from statrails.worker.runtimes import RUNTIMES, default_runtimes
from statrails.worker.runtimes.r import RSCRIPT_FLAGS, RRuntime, USER_LIBRARY_SENTINEL, default_env_prefix

LABEL = "Créatinine (µmol/L)"

# One probe per runtime: prints a JSON object describing the process it runs in.
PROBES = {
    "r": r"""
suppressPackageStartupMessages({ library(jsonlite); library(arrow) })
label_file <- commandArgs(TRUE)[1]
collate_launch <- Sys.getlocale("LC_COLLATE")  # as the launch environment set it
# What every StatRails R entrypoint does (run_tool.R, load_source.R, exported script.R):
# bare R under C.UTF-8 does not sort bytewise.
invisible(Sys.setlocale("LC_COLLATE", "C"))
cat(toJSON(list(
  collate = collate_launch,
  sorted = sort(c("b", "A", "a")),
  env = as.list(Sys.getenv(c("TZ", "OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS",
                             "R_LIBS_USER", "HOME", "R_USER", "STATRAILS_RENVIRON_MARKER"))),
  secret_visible = nzchar(Sys.getenv("STATRAILS_TEST_SECRET")),
  utf8 = l10n_info()[["UTF-8"]],
  label = readLines(label_file, encoding = "UTF-8", warn = FALSE),
  lib_paths = I(.libPaths()),
  wd = getwd()
), auto_unbox = TRUE))
""",
}


@pytest.fixture(params=sorted(RUNTIMES))
def runtime(request):
    return default_runtimes()[request.param]


def probe(rt, tmp_path: Path, extra_env: dict | None = None) -> tuple[subprocess.CompletedProcess, dict | None]:
    """Run the runtime's probe from an empty per-job home, as a job would."""
    script = tmp_path / "probe.R"
    script.write_text(PROBES[rt.name], encoding="utf-8")
    label_file = tmp_path / "label.txt"
    label_file.write_text(LABEL + "\n", encoding="utf-8")
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    spec = rt.launch_spec(script, [str(label_file)], home=home)
    env = {**spec.env, **(extra_env or {})}
    proc = subprocess.run(spec.argv, env=env, cwd=spec.cwd, capture_output=True, timeout=180)
    try:
        out = json.loads(proc.stdout.decode("utf-8"))
    except ValueError:
        out = None
    return proc, out


def test_probe_runs_and_exits_cleanly(runtime, tmp_path):
    """Arrow is loaded: without PROCESSOR_ARCHITECTURE on Windows R crashes on exit."""
    proc, out = probe(runtime, tmp_path)
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    assert out is not None
    assert Path(out["wd"]).resolve() == (tmp_path / "home").resolve()
    assert Path(out["env"]["HOME"]).resolve() == (tmp_path / "home").resolve()


# ---------------------------------------------------------------- #4 profiles

@pytest.fixture
def planted(tmp_path, monkeypatch):
    """A user profile and user .Renviron in the job's home (= its working
    directory, where R looks first), and a site profile named by R_PROFILE in
    the worker's environment. Profiles write marker files."""
    home = tmp_path / "home"
    home.mkdir()
    markers = {"user": tmp_path / "user_profile_loaded", "site": tmp_path / "site_profile_loaded"}
    (home / ".Rprofile").write_text(f'writeLines("x", "{markers["user"].as_posix()}")\n', encoding="utf-8")
    site = tmp_path / "site.Rprofile"
    site.write_text(f'writeLines("x", "{markers["site"].as_posix()}")\n', encoding="utf-8")
    (home / ".Renviron").write_text("STATRAILS_RENVIRON_MARKER=loaded\n", encoding="utf-8")
    monkeypatch.setenv("R_PROFILE", str(site))
    monkeypatch.setenv("R_PROFILE_USER", str(home / ".Rprofile"))
    return {"markers": markers, "site": site}


def test_control_without_flags_loads_planted_files(runtime, tmp_path, planted):
    """Control: the same launch without the isolation flags (and with
    R_PROFILE passed explicitly) loads all three files, so the check below can fail."""
    script = tmp_path / "probe.R"
    script.write_text(PROBES[runtime.name], encoding="utf-8")
    (tmp_path / "label.txt").write_text(LABEL, encoding="utf-8")
    spec = runtime.launch_spec(script, [str(tmp_path / "label.txt")], home=tmp_path / "home")
    argv = [a for a in spec.argv if a not in RSCRIPT_FLAGS]
    proc = subprocess.run(argv, env={**spec.env, "R_PROFILE": str(planted["site"])}, cwd=spec.cwd,
                          capture_output=True, timeout=180)
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    assert all(m.exists() for m in planted["markers"].values())
    assert json.loads(proc.stdout.decode("utf-8"))["env"]["STATRAILS_RENVIRON_MARKER"] == "loaded"


def test_job_launch_skips_profiles_and_renviron(runtime, tmp_path, planted):
    proc, out = probe(runtime, tmp_path)
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    assert not any(m.exists() for m in planted["markers"].values())
    assert out["env"]["STATRAILS_RENVIRON_MARKER"] == ""


def test_worker_job_and_preparation_skip_profiles(tmp_path, planted, prepared):
    worker = Worker("ws://unused", "t", "test", prepared, TOOLKITS_DIR)
    job = {"type": "job", "job_id": "j1", "tool_id": "survival.km_median", "card_version": "0.1.0",
           "dataset_id": "lung", "roles": {"time": "time", "event": "event", "group": "sex"},
           "args": {}, "na_action": "refuse"}
    assert asyncio.run(worker.run_job(job))["response"]["status"] == "ok"
    prepare_dataset("lung", load_config()["lung"], cache_dir=tmp_path / "cache", refresh=True)
    assert not any(m.exists() for m in planted["markers"].values())


# ------------------------------------------------------------ #5-#8 contract

def test_secret_in_worker_env_is_not_visible(runtime, tmp_path, monkeypatch):
    monkeypatch.setenv("STATRAILS_TEST_SECRET", "leak")
    spec = runtime.launch_spec("x", home=tmp_path)
    assert "STATRAILS_TEST_SECRET" not in spec.env
    proc, out = probe(runtime, tmp_path)
    assert out["secret_visible"] is False


def test_collation_is_c(runtime, tmp_path):
    _, out = probe(runtime, tmp_path)
    # The launch environment: Linux sets LC_ALL=C.UTF-8, Windows reports plain "C". The probe then sets
    # LC_COLLATE=C as the entrypoints do, so the sort below is bytewise on both.
    assert out["collate"] in {"C", "C.UTF-8"}
    assert out["sorted"] == ["A", "a", "b"]


def test_timezone_and_threads_are_fixed(runtime, tmp_path):
    _, out = probe(runtime, tmp_path)
    env = out["env"]
    assert (env["TZ"], env["OMP_NUM_THREADS"], env["OPENBLAS_NUM_THREADS"], env["MKL_NUM_THREADS"]) == ("UTC", "1", "1", "1")


def test_utf8_locale_and_text_round_trip(runtime, tmp_path):
    _, out = probe(runtime, tmp_path)
    assert out["utf8"] is True
    assert out["label"] == LABEL


# --------------------------------------------------------- #9-#10 libraries

@pytest.fixture
def managed_r(monkeypatch):
    monkeypatch.delenv("STATRAILS_RSCRIPT", raising=False)
    return RRuntime()


def test_managed_libpaths_are_inside_the_env(managed_r, tmp_path):
    proc, out = probe(managed_r, tmp_path)
    prefix = managed_r.prefix.resolve()
    libs = [Path(p).resolve() for p in out["lib_paths"]]
    assert libs and all(p.is_relative_to(prefix) for p in libs), libs
    sentinel = Path(out["env"]["R_LIBS_USER"])
    assert sentinel.name == USER_LIBRARY_SENTINEL and not sentinel.exists()


def test_managed_describe(managed_r):
    d = managed_r.describe()
    assert d["managed"] is True and d["env_name"] == "default"
    assert d["r_version"] == "4.5.1"
    assert d["isolation"]["collate"] == "C" and d["isolation"]["utf8"] is True
    lock = managed_r.lockfile()
    assert lock is not None and d["lockfile_sha256"].startswith("sha256:")


def _rscript_outside_env() -> str:
    """A system Rscript if there is one; otherwise the env's own Rscript, which
    as an override is still an unmanaged runtime."""
    prefix = default_env_prefix().resolve()
    found = shutil.which("Rscript")
    if found and not Path(found).resolve().is_relative_to(prefix):
        return found
    return str(RRuntime(env_prefix=prefix).rscript)


def test_unmanaged_runtime_keeps_parent_libraries(tmp_path, monkeypatch):
    """The parent's libraries (here an extra R_LIBS directory plus whatever R
    resolves by default) reach the child, so R still finds its packages."""
    extra = tmp_path / "extra_lib"
    extra.mkdir()
    monkeypatch.setenv("R_LIBS", str(extra))
    monkeypatch.setenv("STATRAILS_RSCRIPT", _rscript_outside_env())
    rt = RRuntime()
    assert rt.managed is False
    proc, out = probe(rt, tmp_path)  # loads jsonlite + arrow from the parent's libraries
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    assert extra.resolve() in [Path(p).resolve() for p in out["lib_paths"]]
    assert out["env"]["R_LIBS_USER"] != USER_LIBRARY_SENTINEL and USER_LIBRARY_SENTINEL not in out["env"]["R_LIBS_USER"]
    d = rt.describe()
    assert d["managed"] is False and d["lockfile_sha256"] is None and d["env_name"] is None


def test_unmanaged_runtime_passes_r_libs_user_through(tmp_path, monkeypatch):
    monkeypatch.setenv("R_LIBS_USER", str(tmp_path / "userlib"))
    monkeypatch.setenv("STATRAILS_RSCRIPT", _rscript_outside_env())
    spec = RRuntime().launch_spec("x", home=tmp_path)
    assert spec.env["R_LIBS_USER"] == str(tmp_path / "userlib")


# ------------------------------------------------------- #11 unknown runtime

class SpyRuntime:
    name = "r"

    def __init__(self):
        self.calls = 0

    def describe(self):
        return {"name": "r"}

    async def run(self, request, timeout):
        self.calls += 1
        return {"status": "ok", "outputs": [], "warnings": []}


def test_unknown_runtime_is_refused_without_a_process(cards_copy, prepared, monkeypatch):
    card = cards_copy / "survival" / "km_median.yaml"
    card.write_text(card.read_text(encoding="utf-8") + "runtime: python\n", encoding="utf-8")

    def no_process(*a, **k):
        raise AssertionError("a process was started")

    monkeypatch.setattr(subprocess, "Popen", no_process)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", no_process)
    spy = SpyRuntime()
    worker = Worker("ws://unused", "t", "test", prepared, cards_copy, runtimes={"r": spy})
    job = {"type": "job", "job_id": "j1", "tool_id": "survival.km_median", "card_version": "0.1.0",
           "dataset_id": "lung", "roles": {"time": "time", "event": "event", "group": "sex"},
           "args": {}, "na_action": "refuse"}
    resp = asyncio.run(worker.run_job(job))["response"]
    assert resp["status"] == "error" and resp["reason"] == "unsupported_runtime"
    assert "'python'" in resp["message"]
    assert spy.calls == 0
