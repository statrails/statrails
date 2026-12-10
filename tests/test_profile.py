"""Dataset profiling (profile_dataset plan, P0: findings, suppression, derive
checks). Pure polars; no R."""

from __future__ import annotations

import json

import polars as pl
import pytest
import yaml

from statrails.data import engine
from statrails.data.profile import profile
from statrails.data.spec import load_specs


def prepare(tmp_path, df: pl.DataFrame, entry: dict | None = None, name: str = "d"):
    """Register `df` as dataset `name` (parquet source) and prepare it."""
    df.write_parquet(tmp_path / f"{name}.parquet")
    cfg = tmp_path / "datasets.yaml"
    cfg.write_text(yaml.safe_dump({"datasets": {name: {"source": f"{name}.parquet", **(entry or {})}}},
                                  sort_keys=False), encoding="utf-8")
    return engine.prepare(load_specs(cfg)[name], tmp_path / "cache", refresh=True)


def of_kind(out: dict, kind: str) -> list[dict]:
    return [f for f in out["findings"] if f["kind"] == kind]


def column(out: dict, name: str) -> dict:
    return next(c for c in out["columns"] if c["name"] == name)


def apply(entry: dict, suggestion: str) -> dict:
    """Paste a suggestion into a dataset entry, as next_steps describes."""
    entry = dict(entry)
    lines = suggestion.split("\n")
    steps = [yaml.safe_load(line)[0] for line in lines if line.startswith("- ")]
    if steps:
        entry["steps"] = [*entry.get("steps", []), *steps]
    for line in lines:
        if not line.startswith("- "):
            entry.update(yaml.safe_load(line))
    return entry


def trial(n: int = 40) -> pl.DataFrame:
    return pl.DataFrame({
        "USUBJID": [f"SUBJ-{i:04d}" for i in range(n)],
        "AVAL": [float(10 + i) for i in range(n)],
        "CNSR": [i % 2 for i in range(n)],
        "ARM": ["Drug" if i % 4 else "Placebo" for i in range(n)],
    })


# verification 1 --------------------------------------------------------------


def test_censor_flag_is_reported_inverted_and_the_suggestion_works(tmp_path):
    p = prepare(tmp_path, trial())
    out = profile(p)
    (f,) = of_kind(out, "event_coding")
    assert f["columns"] == ["CNSR"] and "1 - CNSR" in f["suggestion"]
    fixed = prepare(tmp_path, trial(), apply({}, f["suggestion"]))
    assert [c["role"] for c in fixed.metadata["columns"] if c["name"] == "event"] == ["event"]
    assert not of_kind(profile(fixed), "event_coding")


def test_one_two_coding(tmp_path):
    df = pl.DataFrame({"time": [float(i + 1) for i in range(20)], "status": [1 + i % 2 for i in range(20)]})
    (f,) = of_kind(profile(prepare(tmp_path, df)), "event_coding")
    assert "CASE WHEN status = 2 THEN 1 WHEN status = 1 THEN 0 END" in f["suggestion"]
    prepare(tmp_path, df, apply({}, f["suggestion"]))


def test_role_suggestion_only_offers_what_the_data_can_satisfy(tmp_path):
    p = prepare(tmp_path, trial())
    (f,) = of_kind(profile(p), "role_suggestion")
    fixed = prepare(tmp_path, trial(), apply({}, f["suggestion"]))
    assert {c["role"]: c["name"] for c in fixed.metadata["columns"] if c["role"]} == {
        "subject_id": "USUBJID", "time": "AVAL", "event": "event"}


# verification 2 --------------------------------------------------------------


def test_repeated_subject_names_the_column_that_splits_rows(tmp_path):
    df = pl.concat([trial(12).with_columns(PARAMCD=pl.lit(code)) for code in ("OS", "PFS")])
    (f,) = of_kind(profile(prepare(tmp_path, df)), "duplicate_subject")
    assert f["columns"] == ["USUBJID", "PARAMCD"] and "PARAMCD = 'OS'" in f["suggestion"]
    assert prepare(tmp_path, df, apply({}, f["suggestion"])).metadata["n_rows"] == 12


def test_repeated_subject_by_visit_suggests_the_visit_role(tmp_path):
    df = pl.DataFrame({"SUBJID": [f"S{i}" for i in range(12)] * 2, "week": [1] * 12 + [2] * 12,
                       "score": [float(i) for i in range(24)]})
    (f,) = of_kind(profile(prepare(tmp_path, df)), "duplicate_subject")
    fixed = prepare(tmp_path, df, apply({}, f["suggestion"]))
    assert {c["role"] for c in fixed.metadata["columns"] if c["role"]} == {"subject_id", "visit"}


# verification 3, 4 -----------------------------------------------------------


def test_sentinels_in_numbers_and_text(tmp_path):
    df = pl.DataFrame({"weight": [70.0, -99.0] + [60.0 + i for i in range(18)],
                       "smoker": ["yes", "."] + ["no", "yes"] * 9})
    out = profile(prepare(tmp_path, df))
    by_col = {f["columns"][0]: f for f in of_kind(out, "sentinel")}
    assert by_col["weight"]["suggestion"] == "- na_values: {weight: [-99]}"
    assert by_col["smoker"]["suggestion"] == '- na_values: {smoker: ["."]}'
    assert "<5 row(s)" in by_col["weight"]["message"]
    entry = apply(apply({}, by_col["weight"]["suggestion"]), by_col["smoker"]["suggestion"])
    fixed = prepare(tmp_path, df, entry)
    assert [c["n_missing"] for c in fixed.metadata["columns"]] == [1, 1]


@pytest.mark.parametrize("fmt, sql", [("2020-01-{:02d}", "DATE(visit_day)"),
                                      ("1/{}/2020", "DATE(visit_day, '%m/%d/%Y')")])
def test_dates_written_as_text(tmp_path, fmt, sql):
    df = pl.DataFrame({"visit_day": [fmt.format(i + 1) for i in range(28)]})
    (f,) = of_kind(profile(prepare(tmp_path, df)), "date_text")
    assert yaml.safe_load(f["suggestion"])[0]["derive"] == {"visit_day_date": sql}
    fixed = prepare(tmp_path, df, apply({}, f["suggestion"]))
    assert fixed.metadata["columns"][-1]["type"] == "date"


def test_coded_numeric_and_awkward_column_names(tmp_path):
    df = pl.DataFrame({"tumor grade": [1, 2, 3] * 10, "yes": [0.5 * i for i in range(30)]})
    (f,) = of_kind(profile(prepare(tmp_path, df)), "coded_numeric")
    assert f["columns"] == ["tumor grade"]
    fixed = prepare(tmp_path, df, apply({}, f["suggestion"]))
    assert fixed.metadata["columns"][-1]["levels"] == ["label 1", "label 2", "label 3"]


def test_inferred_levels_constant_all_missing_and_negative_time(tmp_path):
    df = pl.DataFrame({"arm": ["b", "a"] * 10, "study": ["X1"] * 20, "empty": [None] * 20,
                       "time": [-1.0] + [float(i) for i in range(19)]}, schema_overrides={"empty": pl.String})
    out = profile(prepare(tmp_path, df))
    inferred = {f["columns"][0]: f["suggestion"] for f in of_kind(out, "inferred_levels")}
    assert inferred["arm"] == '- levels: {arm: ["a", "b"]}'
    (constant,), (empty,), (negative,) = (of_kind(out, k) for k in ("constant", "all_missing", "time_negative"))
    assert (constant["suggestion"], empty["suggestion"]) == ("- drop: [study]", "- drop: [empty]")
    assert negative["columns"] == ["time"] and "suggestion" not in negative
    fixed = prepare(tmp_path, df, apply(apply({}, constant["suggestion"]), empty["suggestion"]))
    assert [c["name"] for c in fixed.metadata["columns"]] == ["arm", "time"]


# verification 5, 6 -----------------------------------------------------------


def test_small_counts_are_suppressed(tmp_path):
    df = pl.DataFrame({"g": ["rare"] * 3 + ["common"] * 12, "x": [float(i) for i in range(15)],
                       "few": [1.5, 2.5, 3.5] + [None] * 12})
    out = profile(prepare(tmp_path, df))
    assert column(out, "g")["counts"] == {"common": 12, "rare": "<5"}
    assert column(out, "x")["quantiles"] == [0, 3.5, 7, 10.5, 14]
    assert "quantiles" not in column(out, "few")  # 3 values: a summary would be the values


def test_no_value_of_an_identifier_or_free_text_column_appears(tmp_path):
    n = 30
    df = pl.DataFrame({
        "USUBJID": [f"SECRET-{i}" for i in range(n)],
        "patient": [900100 + i for i in range(n)],  # a numeric identifier by name
        "note": [f"HIDDEN note {i}" for i in range(n)],
        "SITEID": ["CLINIC-A", "CLINIC-B"] * 15,
        "arm": ["a", "b"] * 15,
    })
    entry = {"steps": [{"derive": {"site2": "SITEID", "pid": "patient + 0"}}], "column_roles": {"subject_id": "USUBJID"}}
    out = profile(prepare(tmp_path, df, entry))
    text = json.dumps(out)
    for secret in ("SECRET-", "9001", "HIDDEN"):
        assert secret not in text
    for name in ("USUBJID", "patient", "note", "SITEID"):
        assert set(column(out, name)) <= {"name", "type", "role", "n_missing", "n_distinct", "levels_source"}, name
    # SITEID's values may show only through a column derived from it, never through itself.
    assert all("SITEID" not in cell for d in out["derived"] for cell in d.get("crosstab", []))


def test_values_that_do_not_repeat_are_not_listed(tmp_path):
    """8 rows, 8 distinct values: a cross-tab would be the rows themselves."""
    df = pl.DataFrame({"AVAL": [101.0 + i for i in range(8)]})
    out = profile(prepare(tmp_path, df, {"steps": [{"derive": {"months": "AVAL / 2"}}]}))
    assert out["derived"] == [{"column": "months", "expr": "AVAL / 2", "n_distinct": 8, "n_missing": 0}]
    assert not of_kind(out, "coded_numeric")


# verification 7 --------------------------------------------------------------


def test_derived_crosstab_has_the_counts_data_check_prints(tmp_path):
    df = pl.DataFrame({"CNSR": [0] * 12 + [1] * 3})
    p = prepare(tmp_path, df, {"steps": [{"derive": {"event": "1 - CNSR"}}]})
    (d,) = profile(p)["derived"]
    assert d["column"] == "event" and d["expr"] == "1 - CNSR"
    assert d["crosstab"] == [{"CNSR": 0, "event": 1, "n": 12}, {"CNSR": 1, "event": 0, "n": "<5"}]
    stored = json.loads((p.out_dir / "recipe.json").read_text(encoding="utf-8"))["derive_checks"]
    assert [c[-1] for c in stored[0]["cells"]] == [12, 3]


# behaviour around the cache and the output shape ----------------------------


def test_cache_from_before_profiling_is_rebuilt_with_the_same_recipe_hash(tmp_path):
    p = prepare(tmp_path, trial(), {"steps": [{"derive": {"event": "1 - CNSR"}}]})
    path = p.out_dir / "recipe.json"
    recipe = json.loads(path.read_text(encoding="utf-8"))
    del recipe["derive_checks"]
    path.write_text(json.dumps(recipe), encoding="utf-8")
    again = engine.prepare(p.spec, tmp_path / "cache")
    assert again.recipe_hash == p.recipe_hash
    assert profile(again)["derived"][0]["column"] == "event"


def test_dataset_prepared_again_since_the_worker_started(tmp_path):
    old = prepare(tmp_path, trial())
    prepare(tmp_path, trial(), {"steps": [{"drop": ["ARM"]}]})
    out = profile(old)
    assert out["reason"] == "dataset_changed" and "Restart the worker" in out["message"]


def test_wide_data_and_column_selection(tmp_path):
    df = pl.DataFrame({**{f"v{i}": [1.0] * 12 for i in range(120)}, "arm": ["a", "b"] * 6})
    p = prepare(tmp_path, df)
    out = profile(p)
    assert len(out["columns"]) == 50 and len(out["findings"]) == 100 and "121 columns" in out["message"]
    picked = profile(p, ["arm", "nope"])
    assert [c["name"] for c in picked["columns"]] == ["arm"] and picked["unknown"] == ["nope"]
    assert {f["kind"] for f in picked["findings"]} == {"inferred_levels"}


def test_review_list_only_for_drafts(tmp_path):
    p = prepare(tmp_path, trial())
    assert profile(p)["review"][-1] == "then: statrails data confirm d"
    p.metadata["status"] = "confirmed"
    assert profile(p)["review"] == []


def test_sentinel_in_an_integer_column(tmp_path):
    df = pl.DataFrame({"age": [999, -99] + list(range(30, 48))})
    (f,) = of_kind(profile(prepare(tmp_path, df)), "sentinel")
    assert f["suggestion"] == "- na_values: {age: [-99, 999]}"
    assert prepare(tmp_path, df, apply({}, f["suggestion"])).metadata["columns"][0]["n_missing"] == 2


def test_filter_suggestion_skips_unused_levels(tmp_path):
    df = pl.concat([trial(12).with_columns(PARAMCD=pl.lit(code)) for code in ("OS", "PFS")])
    entry = {"steps": [{"levels": {"PARAMCD": ["EFS", "OS", "PFS"]}}]}
    (f,) = of_kind(profile(prepare(tmp_path, df, entry)), "duplicate_subject")
    assert "PARAMCD = 'OS'" in f["suggestion"] and "EFS" not in f["message"]


def test_empty_dataset_has_no_findings(tmp_path):
    out = profile(prepare(tmp_path, trial().head(0)))
    assert out["status"] == "ok" and out["n_rows"] == 0 and out["findings"] == []
