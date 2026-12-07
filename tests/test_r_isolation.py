"""R runs skip the user's and the site's R profiles (rscript_cmd flags)."""

import asyncio
import subprocess

import pytest

from statrails.paths import TOOLKITS_DIR, rscript
from statrails.worker.client import Worker
from statrails.worker.datasets import load_config, prepare_dataset


@pytest.fixture
def planted_profiles(tmp_path, monkeypatch):
    """User and site profiles that each write a marker file when R loads them."""
    markers = {}
    for kind, env in (("user", "R_PROFILE_USER"), ("site", "R_PROFILE")):
        marker = tmp_path / f"{kind}_profile_loaded"
        profile = tmp_path / f"{kind}.Rprofile"
        profile.write_text(f'writeLines("loaded", "{marker.as_posix()}")\n', encoding="utf-8")
        monkeypatch.setenv(env, str(profile))
        markers[kind] = marker
    return markers


def test_control_plain_rscript_loads_planted_profiles(planted_profiles):
    """Without the flags R loads both profiles, so the checks below can fail."""
    subprocess.run([rscript(), "-e", "0"], capture_output=True, timeout=120, check=True)
    assert all(m.exists() for m in planted_profiles.values())


def test_worker_job_skips_profiles(planted_profiles, prepared):
    worker = Worker("ws://unused", "t", "test", prepared, TOOLKITS_DIR)
    job = {"type": "job", "job_id": "j1", "tool_id": "survival.km_median", "card_version": "0.1.0",
           "dataset_id": "lung", "roles": {"time": "time", "event": "event", "group": "sex"},
           "args": {}, "na_action": "refuse"}
    resp = asyncio.run(worker.run_job(job))["response"]
    assert resp["status"] == "ok"
    assert not any(m.exists() for m in planted_profiles.values())


def test_dataset_preparation_skips_profiles(planted_profiles, tmp_path):
    prepare_dataset("lung", load_config()["lung"], cache_dir=tmp_path / "cache", refresh=True)
    assert not any(m.exists() for m in planted_profiles.values())
