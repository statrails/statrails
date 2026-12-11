import os
import shutil
import subprocess
from pathlib import Path

import pytest

from statrails.paths import TOOLKITS_DIR
from statrails.worker.runtimes import r_runtime


def _slow_ids() -> list[str]:
    lines = (Path(__file__).parent / "slow_tests.txt").read_text(encoding="utf-8").splitlines()
    return [ln.strip() for ln in lines if ln.strip() and not ln.startswith("#")]


# Module-scoped fixtures that cost >= 30 s once (the cost lands on the first test that uses them, so marking
# only that test would just move it): every test of the module using one is `slow`.
SLOW_FIXTURES = {
    "tests/test_export_scripts.py": {"exported"},         # 714 s: every ok golden run through the worker
    "tests/test_e2e_descriptive.py": {"stack", "runs"},   # ~200 s
    "tests/test_missing_data_rbmi.py": {"r_results"},     # ~110 s: rbmi imputations
    "tests/test_e2e_registration.py": {"registered"},     # ~37 s
}


# Whole modules that are many small R / subprocess runs (78, 57 and 48 test-seconds on the 4-CPU test VM):
# moved to the full tier to keep the fast tier within its time budget.
SLOW_MODULES = {"tests/test_pairing.py", "tests/test_oauth.py", "tests/test_isolation.py"}


def pytest_collection_modifyitems(config, items):
    """Mark the tests listed in slow_tests.txt, in a SLOW_MODULES module or using a SLOW_FIXTURES fixture
    `slow` (tiered, never skipped: the full tier runs them)."""
    slow = _slow_ids()
    marker = pytest.mark.slow
    for item in items:
        nid = item.nodeid.replace("\\", "/")
        if nid.split("::")[0] in SLOW_MODULES or SLOW_FIXTURES.get(nid.split("::")[0], set()) & set(item.fixturenames):
            item.add_marker(marker)
        elif any(nid == s or nid.startswith(s + "[") or ("[" in s and not s.endswith("]") and nid.startswith(s)) for s in slow):
            item.add_marker(marker)


@pytest.fixture(scope="session")
def statrails_home(tmp_path_factory) -> Path:
    """An isolated STATRAILS_HOME for the whole test session."""
    home = tmp_path_factory.mktemp("statrails_home")
    old = os.environ.get("STATRAILS_HOME")
    os.environ["STATRAILS_HOME"] = str(home)
    yield home
    if old is None:
        os.environ.pop("STATRAILS_HOME", None)
    else:
        os.environ["STATRAILS_HOME"] = old


@pytest.fixture(scope="session")
def prepared(statrails_home):
    """Every dataset in the shipped datasets.yaml, prepared once per session."""
    from statrails.worker.datasets import prepare_all

    return prepare_all(cache_dir=statrails_home / "cache")


@pytest.fixture
def cards_copy(tmp_path) -> Path:
    """A writable copy of toolkits/ (for card-version and golden-mismatch tests)."""
    dest = tmp_path / "cards"
    shutil.copytree(TOOLKITS_DIR, dest)
    return dest


def run_r(script, args=(), *, home: Path, input: str | None = None, timeout: float = 600, expr: bool = False):
    """Run an R script (or `-e` expression) exactly as the worker launches R."""
    rt = r_runtime()
    spec = rt.launch_spec_expr(script, args, home=home) if expr else rt.launch_spec(script, args, home=home)
    return subprocess.run(spec.argv, env=spec.env, cwd=spec.cwd, input=input, capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=timeout)


def bump_card_version(cards_dir: Path, tool: str = "km_median", new: str = "0.1.1") -> None:
    path = cards_dir / "survival" / f"{tool}.yaml"
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("version: 0.1.0", f"version: {new}", 1), encoding="utf-8")


# R helper for drivers that build their data in R: writes the data.parquet +
# contract.json an exported script reads (factors stored as text, as the data
# contract requires). Needs column_type() from runtime/R/canonical.R.
R_WRITE_PREPARED = r"""
write_prepared <- function(data, dir, hash = NULL) {
  dir.create(dir, recursive = TRUE, showWarnings = FALSE)
  cols <- lapply(names(data), function(n) {
    type <- column_type(data[[n]])
    col <- list(name = n, type = type)
    if (type == "factor") col$levels <- as.list(levels(data[[n]]))
    col
  })
  out <- data
  for (n in names(out)) if (is.factor(out[[n]])) out[[n]] <- as.character(out[[n]])
  arrow::write_parquet(out, file.path(dir, "data.parquet"))
  contract <- list(contract_version = 1L, n_rows = nrow(data), hash = hash, columns = cols)
  writeLines(jsonlite::toJSON(contract, auto_unbox = TRUE), file.path(dir, "contract.json"))
}
"""
