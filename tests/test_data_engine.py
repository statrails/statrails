"""The polars preparation engine (statrails.data): spec parsing, sources,
steps, level inference and sources, role contracts, metadata, caching.
Plan verification #6-#16, #29-#31, #39."""

from __future__ import annotations

import json
import textwrap
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import polars as pl
import pyarrow as pa
import pyarrow.parquet as pq
import pyreadstat
import pytest

from statrails.data import contract as C
from statrails.data.engine import prepare, prepare_all
from statrails.data.roles import RoleError
from statrails.data.spec import SpecError, load_specs, parse_entry, recipe_hash
from statrails.data.steps import StepError
from statrails.paths import RUNTIME_R_DIR, TOOLKITS_DIR, load_cards

from conftest import run_r


def write_yaml(dir_: Path, text: str) -> Path:
    path = dir_ / "datasets.yaml"
    path.write_text(textwrap.dedent(text), encoding="utf-8")
    return path


def prep(dir_: Path, text: str, **kw):
    return prepare_all(load_specs(write_yaml(dir_, text)), dir_ / "cache", **kw)


def meta_col(p, name: str) -> dict:
    return next(c for c in p.metadata["columns"] if c["name"] == name)


@pytest.fixture
def adtte(tmp_path) -> Path:
    """A two-endpoint ADTTE-like XPT with SAS labels; CNSR is stored as float."""
    df = pl.DataFrame({
        "USUBJID": [f"S{i:03d}" for i in range(6)] * 2,
        "PARAMCD": ["OS"] * 6 + ["PFS"] * 5 + ["PFS"],
        "AVAL": [10.0, 20, 30, 40, 50, 60] * 2,
        "CNSR": [0.0, 1, 0, 1, 0, 0] * 2,
        "TRT01P": ["Drug 10mg", "Placebo", "Drug 20mg"] * 4,
    })
    pyreadstat.write_xport(df, str(tmp_path / "adtte.xpt"),
                           column_labels=["Subject", "Parameter", "Analysis value", "Censor", "Planned treatment"])
    return tmp_path


ADTTE_YAML = """
datasets:
  adtte:
    source: adtte.xpt
    serve: false
  os:
    from: adtte
    description: Overall survival
    steps:
      - filter: "PARAMCD = 'OS'"
      - derive: {event: "1 - CNSR", time_months: "AVAL / 30.4375"}
      - levels: {TRT01P: [Placebo, "Drug 10mg", "Drug 20mg"]}
      - select: [USUBJID, TRT01P, AVAL, time_months, event]
    labels: {time_months: "Time to death or censoring, months"}
    column_roles: {subject_id: USUBJID, time: time_months, event: event}
"""


# ------------------------------------------------------------------ views, SQL, roles


def test_xpt_view_filter_derive_and_event(adtte):
    out = prep(adtte, ADTTE_YAML)
    os_ = out["os"]
    assert os_.metadata["n_rows"] == 6  # #12: the OS rows only
    df = pl.read_parquet(os_.data_path)
    assert df.schema["event"] == pl.Int32  # #6: float 0/1 CNSR -> int32 event
    assert df["event"].to_list() == [1, 0, 1, 0, 1, 1]
    assert meta_col(os_, "event")["type"] == "integer" and meta_col(os_, "event")["role"] == "event"
    trt = meta_col(os_, "TRT01P")
    assert trt["levels"] == ["Placebo", "Drug 10mg", "Drug 20mg"] and trt["levels_source"] == "declared"
    assert meta_col(os_, "AVAL")["label"] == "Analysis value"  # carried from the SAS label through the view
    assert meta_col(os_, "time_months")["label"] == "Time to death or censoring, months"
    assert os_.metadata["view_of"] == "adtte"
    assert C.check(os_.data_path, os_.contract) == []


def test_metadata_has_no_local_path(adtte):
    """#15."""
    out = prep(adtte, ADTTE_YAML)
    for p in out.values():
        text = (p.out_dir / "metadata.json").read_text(encoding="utf-8")
        assert str(adtte) not in text and str(adtte).replace("\\", "/") not in text
        assert str(adtte).replace("\\", "\\\\") not in text
        assert p.metadata["source"] == "file:adtte.xpt"
        assert len(p.metadata["source_sha256"]) == 64


def test_source_change_rebuilds_without_refresh(adtte):
    """#16."""
    first = prep(adtte, ADTTE_YAML)["os"]
    again = prep(adtte, ADTTE_YAML)["os"]
    assert again.recipe_hash == first.recipe_hash
    data, _ = pyreadstat.read_xport(str(adtte / "adtte.xpt"), output_format="polars")
    pyreadstat.write_xport(data.with_columns(pl.col("AVAL") * 2), str(adtte / "adtte.xpt"))
    changed = prep(adtte, ADTTE_YAML)["os"]
    assert changed.recipe_hash != first.recipe_hash
    assert changed.metadata["hash"] != first.metadata["hash"]


def test_derive_parse_error_names_dataset_step_and_expression(tmp_path):
    """#7."""
    pl.DataFrame({"a": [1, 2]}).write_csv(tmp_path / "a.csv")
    with pytest.raises(StepError) as e:
        prep(tmp_path, """
        datasets:
          d:
            source: a.csv
            steps:
              - filter: "a > 0"
              - derive: {b: "a +* 2"}
        """)
    msg = str(e.value)
    assert "dataset 'd'" in msg and "step 2" in msg and "a +* 2" in msg


def test_duration_derive_points_to_datediff(tmp_path):
    """#8."""
    pl.DataFrame({"s": ["2024-01-01"], "e": ["2024-02-01"]}).write_csv(tmp_path / "a.csv")
    with pytest.raises(StepError, match="DATEDIFF"):
        prep(tmp_path, """
        datasets:
          d:
            source: a.csv
            steps:
              - derive: {d: "DATE(e) - DATE(s)"}
        """)
    out = prep(tmp_path, """
    datasets:
      d:
        source: a.csv
        steps:
          - derive: {days: "DATEDIFF('day', DATE(s), DATE(e))"}
    """)
    assert pl.read_parquet(out["d"].data_path)["days"].to_list() == [31]


def test_r_derive_needs_an_r_source(tmp_path):
    """#9."""
    pl.DataFrame({"a": [1]}).write_csv(tmp_path / "a.csv")
    with pytest.raises(SpecError, match="R source"):
        load_specs(write_yaml(tmp_path, """
        datasets:
          d: {source: a.csv, derive: {b: "a + 1"}}
        """))


def test_from_cycle_names_both_ids(tmp_path):
    """#10."""
    with pytest.raises(SpecError) as e:
        load_specs(write_yaml(tmp_path, """
        datasets:
          a: {from: b}
          b: {from: a}
        """))
    assert "'from:' cycle" in str(e.value) and "a" in str(e.value) and "b" in str(e.value)


def test_unknown_keys_and_steps_refused(tmp_path):
    with pytest.raises(SpecError, match="unknown key"):
        parse_entry("d", {"source": "a.csv", "colum_roles": {}}, tmp_path)
    with pytest.raises(SpecError, match="unknown step 'mutate'"):
        parse_entry("d", {"source": "a.csv", "steps": [{"mutate": {"b": "a"}}]}, tmp_path)
    with pytest.raises(SpecError, match="exactly one of 'source' or 'from'"):
        parse_entry("d", {"source": "a.csv", "from": "x"}, tmp_path)


def test_pivot_longer_view(tmp_path):
    """#11: wide FEV1_V1..V4 -> long; subject_id + visit passes uniqueness."""
    pl.DataFrame({"SUBJ": ["a", "b", "c"], "ARM": ["P", "T", "P"],
                  **{f"FEV1_V{i}": [float(i), i + 0.5, None] for i in range(1, 5)}}).write_csv(tmp_path / "wide.csv")
    out = prep(tmp_path, r"""
    datasets:
      wide: {source: wide.csv}
      long:
        from: wide
        steps:
          - pivot_longer: {columns: "FEV1_*", names_to: visit, values_to: FEV1, names_pattern: 'FEV1_(V\d+)'}
          - levels: {visit: [V1, V2, V3, V4]}
        column_roles: {subject_id: SUBJ, visit: visit}
    """)
    assert out["long"].metadata["n_rows"] == 4 * out["wide"].metadata["n_rows"]
    df = pl.read_parquet(out["long"].data_path)
    assert df.columns == ["SUBJ", "ARM", "visit", "FEV1"]
    assert df["visit"].to_list()[:4] == ["V1", "V2", "V3", "V4"] and df["SUBJ"].to_list()[:4] == ["a"] * 4
    assert meta_col(out["long"], "visit")["levels_source"] == "declared"
    assert meta_col(out["long"], "SUBJ")["type"] == "character"  # a subject_id is never an inferred factor


def test_duplicate_subject_visit_refused(tmp_path):
    pl.DataFrame({"id": ["a", "a"], "v": ["V1", "V1"]}).write_csv(tmp_path / "a.csv")
    with pytest.raises(RoleError, match="duplicated \\(subject, visit\\)"):
        prep(tmp_path, """
        datasets:
          d: {source: a.csv, steps: [{levels: {v: [V1]}}], column_roles: {subject_id: id, visit: v}}
        """)


def test_event_must_be_whole_zero_one(tmp_path):
    pl.DataFrame({"t": [1.0, 2.0], "e": [0.5, 1.0]}).write_csv(tmp_path / "a.csv")
    with pytest.raises(RoleError, match="event column 'e' must be integer 0/1"):
        prep(tmp_path, """
        datasets:
          d: {source: a.csv, column_roles: {time: t, event: e}}
        """)


def test_na_values(tmp_path):
    (tmp_path / "a.csv").write_text("x,y,z\n1,.,-99\n2,b,3\n.,c,-99\n", encoding="utf-8")
    out = prep(tmp_path, """
    datasets:
      d: {source: a.csv, na_values: ["."], steps: [{na_values: {z: [-99]}}]}
    """)
    df = pl.read_parquet(out["d"].data_path)
    assert df["x"].to_list() == [1, 2, None] and df.schema["x"] == pl.Int32
    assert df["y"].to_list() == [None, "b", "c"]
    assert df["z"].to_list() == [None, 3, None]


# ------------------------------------------------------------------ inference and metadata privacy


def test_inferred_factor_and_free_text(tmp_path):
    """#13, #14, #31."""
    n = 40
    pl.DataFrame({
        "arm": ["B", "A"] * (n // 2),
        "note": [f"comment number {i}" for i in range(n)],
        "code": [f"c{i}" for i in range(n)],  # > 50% distinct: ID-like by ratio
    }).write_csv(tmp_path / "a.csv")
    p = prep(tmp_path, "datasets:\n  d: {source: a.csv}\n")["d"]
    arm = meta_col(p, "arm")
    assert arm["type"] == "factor" and arm["levels_source"] == "inferred" and arm["levels"] == ["A", "B"]
    for name in ("note", "code"):
        col = meta_col(p, name)
        assert col["type"] == "character" and "levels" not in col
    text = (p.out_dir / "metadata.json").read_text(encoding="utf-8")
    assert "comment number" not in text and '"c1"' not in text


def test_many_levels_listed_in_contract_not_metadata(tmp_path):
    """#30 (the worker hello is covered with the server, M3)."""
    levels = [f"L{i:02d}" for i in range(60)]
    pl.DataFrame({"g": levels * 2}).write_csv(tmp_path / "a.csv")
    p = prep(tmp_path, f"datasets:\n  d: {{source: a.csv, steps: [{{levels: {{g: {json.dumps(levels)}}}}}]}}\n")["d"]
    assert next(c for c in p.contract["columns"] if c["name"] == "g")["levels"] == levels
    g = meta_col(p, "g")
    assert g["n_levels"] == 60 and g["levels_truncated"] is True and "levels" not in g
    text = (p.out_dir / "metadata.json").read_text(encoding="utf-8")
    assert not any(f'"{lv}"' in text for lv in levels)


# ------------------------------------------------------------------ level sources


def test_r_source_levels_and_derive(tmp_path):
    out = prep(tmp_path, """
    datasets:
      lung:
        source: survival::lung
        derive: {event: "as.integer(status == 2)", sex: "factor(sex, 1:2, c('Male', 'Female'))"}
        column_roles: {time: time, event: event}
    """)
    sex = meta_col(out["lung"], "sex")
    assert sex["levels"] == ["Male", "Female"] and sex["levels_source"] == "source"
    assert out["lung"].metadata["source"] == "survival::lung" and out["lung"].metadata["source_sha256"] is None


def test_prep_r_script_keeps_levels_and_labels(tmp_path):
    (tmp_path / "prep.R").write_text(textwrap.dedent("""
        d <- data.frame(arm = factor(c("High", "Low"), levels = c("Placebo", "Low", "High")), y = c(1.5, 2))
        attr(d$y, "label") <- "Outcome"
        d
    """), encoding="utf-8")
    p = prep(tmp_path, "datasets:\n  d: {source: prep.R}\n")["d"]
    arm = meta_col(p, "arm")
    assert arm["levels"] == ["Placebo", "Low", "High"] and arm["levels_source"] == "source"
    assert meta_col(p, "y")["label"] == "Outcome"
    assert p.metadata["source"] == "file:prep.R"


def test_prep_py_enum_levels(tmp_path):
    (tmp_path / "prep.py").write_text(textwrap.dedent("""
        import sys, polars as pl
        pl.DataFrame({"arm": pl.Series(["High", "Low"], dtype=pl.Enum(["Placebo", "Low", "High"]))}).write_parquet(sys.argv[1])
    """), encoding="utf-8")
    arm = meta_col(prep(tmp_path, "datasets:\n  d: {source: prep.py}\n")["d"], "arm")
    assert arm["levels"] == ["Placebo", "Low", "High"] and arm["levels_source"] == "source"


def test_parquet_dictionary_levels(tmp_path):
    """A dictionary column (as R and pandas write factors) keeps its level
    list, unused levels included; per-row-group dictionaries that differ fall
    back to inferred levels with a warning."""
    d = pa.DictionaryArray.from_arrays(pa.array([1, 2, 1], pa.int8()), pa.array(["z", "b", "a"]))
    pq.write_table(pa.table({"f": d}), tmp_path / "one.parquet")
    chunks = pa.chunked_array([pa.array(["a", "b", "a", "b"]).dictionary_encode(),
                               pa.array(["c", "a", "c", "a"]).dictionary_encode()])
    pq.write_table(pa.table({"g": chunks}), tmp_path / "two.parquet", row_group_size=4)
    out = prep(tmp_path, "datasets:\n  one: {source: one.parquet}\n  two: {source: two.parquet}\n")
    f = meta_col(out["one"], "f")
    assert f["levels"] == ["z", "b", "a"] and f["levels_source"] == "source"
    g = meta_col(out["two"], "g")
    assert g["levels"] == ["a", "b", "c"] and g["levels_source"] == "inferred"
    assert any("column 'g'" in w for w in out["two"].warnings)


def test_r_written_parquet_factor_levels(tmp_path):
    expr = ("arrow::write_parquet(data.frame(f = factor(c('b', 'a'), levels = c('b', 'a', 'unused'))), "
            "commandArgs(TRUE)[1])")
    proc = run_r(expr, [str(tmp_path / "r.parquet")], home=tmp_path, expr=True)
    assert proc.returncode == 0, proc.stderr
    f = meta_col(prep(tmp_path, "datasets:\n  d: {source: r.parquet}\n")["d"], "f")
    assert f["levels"] == ["b", "a", "unused"] and f["levels_source"] == "source"


# ------------------------------------------------------------------ recipe hash


def test_recipe_hash_tracks_r_package_version(tmp_path):
    """#39."""
    spec = parse_entry("lung", {"source": "survival::lung"}, tmp_path)
    a = recipe_hash(spec, r_versions={"survival": "3.8.6"})
    b = recipe_hash(spec, r_versions={"survival": "3.8.7"})
    assert a != b and a == recipe_hash(spec, r_versions={"survival": "3.8.6"})


def test_recipe_change_is_a_cache_miss(tmp_path):
    pl.DataFrame({"a": [1, 2]}).write_csv(tmp_path / "a.csv")
    one = prep(tmp_path, "datasets:\n  d: {source: a.csv}\n")["d"]
    two = prep(tmp_path, "datasets:\n  d: {source: a.csv, steps: [{filter: 'a > 1'}]}\n")["d"]
    assert one.recipe_hash != two.recipe_hash and two.metadata["n_rows"] == 1


# ------------------------------------------------------------------ #29: golden R sources keep level order


R_LEVELS = r"""
args <- commandArgs(trailingOnly = TRUE)
source(file.path(args[1], "canonical.R"))
cases <- jsonlite::fromJSON(args[2], simplifyVector = FALSE)
res <- list()
for (case in cases) {
  data <- as.data.frame(eval(parse(text = case$dataset), envir = baseenv()))
  for (name in names(case$derive)) data[[name]] <- eval(parse(text = case$derive[[name]]), envir = data, enclos = baseenv())
  back <- read_contract(file.path(case$dir, "data.parquet"), file.path(case$dir, "contract.json"))
  res[[case$id]] <- list(source = lapply(Filter(is.factor, data), levels),
                         loaded = lapply(Filter(is.factor, back), levels),
                         ordered = any(vapply(back, is.ordered, NA)))
}
cat(jsonlite::toJSON(res, auto_unbox = FALSE))
"""


def test_golden_r_sources_keep_level_order(tmp_path):
    recipes: dict[str, tuple[str, dict]] = {}
    for card in load_cards(TOOLKITS_DIR).values():
        for test in card["golden_tests"]:
            key = json.dumps([test["dataset"], test.get("derive") or {}])
            recipes.setdefault(key, (test["dataset"], test.get("derive") or {}))
    specs = {f"g{i}": parse_entry(f"g{i}", {"source": ds, **({"derive": dv} if dv else {})}, tmp_path)
             for i, (ds, dv) in enumerate(recipes.values())}
    from statrails.data.spec import r_package_versions

    versions = r_package_versions({s.r_package for s in specs.values() if s.r_package})
    with ThreadPoolExecutor(4) as pool:
        prepared = dict(zip(specs, pool.map(lambda s: prepare(s, tmp_path / "cache", r_versions=versions),
                                            specs.values())))
    cases = [{"id": k, "dataset": s.source, "derive": s.r_derive, "dir": str(prepared[k].out_dir)}
             for k, s in specs.items()]
    (tmp_path / "cases.json").write_text(json.dumps(cases), encoding="utf-8")
    script = tmp_path / "levels.R"
    script.write_text(R_LEVELS, encoding="utf-8")
    proc = run_r(script, [str(RUNTIME_R_DIR), str(tmp_path / "cases.json")], home=tmp_path, timeout=600)
    assert proc.returncode == 0, proc.stderr
    got = json.loads(proc.stdout)
    n_factors = 0
    for k, p in prepared.items():
        source, loaded = got[k]["source"], got[k]["loaded"]
        # Every source factor keeps its levels in order; text columns may
        # additionally become inferred factors.
        assert {n: loaded.get(n) for n in source} == source, (specs[k].source, specs[k].r_derive)
        for name in set(loaded) - set(source):
            assert meta_col(p, name)["levels_source"] == "inferred"
        assert got[k]["ordered"] == [False]
        for name in source:
            assert meta_col(p, name)["levels_source"] == "source"
            n_factors += 1
    assert n_factors >= 10
    alcohol = [g for g in got.values() if "alcohol" in g["source"]]
    assert alcohol and alcohol[0]["loaded"]["alcohol"] == ["0", "<1", "1-2", "3-5", ">=6"]
