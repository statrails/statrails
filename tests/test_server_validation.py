"""Server-side binding checks (run before any job is sent)."""

import pytest

from statrails.paths import TOOLKITS_DIR, load_cards
from statrails.search import filter_reasons, signature_from_metadata
from statrails.server.validation import ValidationError, validate_run

CARDS = load_cards(TOOLKITS_DIR)

LUNG = {
    "id": "lung",
    "n_rows": 228,
    "columns": [
        {"name": "time", "type": "numeric", "role": "time", "n_missing": 0, "integer_valued": True},
        {"name": "status", "type": "numeric", "n_missing": 0, "integer_valued": True},
        {"name": "age", "type": "numeric", "n_missing": 0, "integer_valued": True},
        {"name": "sex", "type": "factor", "levels": ["Male", "Female"], "n_missing": 0},
        {"name": "ph.ecog", "type": "numeric", "n_missing": 1, "integer_valued": True},
        {"name": "wt.loss", "type": "numeric", "n_missing": 14, "integer_valued": True},
        {"name": "event", "type": "integer", "role": "event", "n_missing": 0, "integer_valued": True},
    ],
}
MGUS2 = {
    "id": "mgus2",
    "n_rows": 1384,
    "columns": [
        {"name": "etime", "type": "numeric", "role": "time", "integer_valued": True},
        {"name": "event_type", "type": "factor", "role": "event_type", "levels": ["censor", "pcm", "death"]},
        {"name": "sex", "type": "factor", "levels": ["F", "M"]},
        {"name": "hgb", "type": "numeric", "integer_valued": False},
    ],
}
TE = {"time": "time", "event": "event"}


def check(tool, roles, args=None, meta=LUNG, na_action="refuse"):
    return validate_run(CARDS[f"survival.{tool}"], meta, roles, args, na_action)


def refused(tool, roles, args=None, meta=LUNG, na_action="refuse") -> ValidationError:
    with pytest.raises(ValidationError) as e:
        check(tool, roles, args, meta, na_action)
    return e.value


def test_valid_binding_passes():
    assert check("km_median", {**TE, "group": "sex"}) == {"time": ["time"], "event": ["event"], "group": ["sex"]}


# Verification #20 -------------------------------------------------------------


def test_group_ph_ecog_refused_naming_role_column_type():
    e = refused("logrank", {**TE, "group": "ph.ecog"})
    msg = " ".join(e.messages)
    assert e.reason == "invalid_roles"
    assert "'group'" in msg and "'ph.ecog'" in msg and "numeric" in msg


def test_strata_ph_ecog_accepted():
    check("logrank", {**TE, "group": "sex", "strata": "ph.ecog"})


def test_strata_non_integer_numeric_refused():
    e = refused("cs_hr_unadjusted", {"time": "etime", "event_type": "event_type", "exposure": "sex", "strata": "hgb"},
                {"cause": "pcm"}, meta=MGUS2)
    msg = " ".join(e.messages)
    assert "'strata'" in msg and "'hgb'" in msg and "not integer-valued" in msg


def test_exposure_and_covariate_accept_factor_or_numeric():
    check("cox_hr_adjusted", {**TE, "exposure": "age", "covariate": ["sex", "ph.ecog"]})


# Verification #9 --------------------------------------------------------------


def test_event_bound_to_unmarked_column_refused():
    e = refused("km_median", {"time": "time", "event": "status"})
    msg = " ".join(e.messages)
    assert "'event'" in msg and "'status'" in msg and "'event'" in msg


def test_time_bound_to_unmarked_column_refused():
    e = refused("km_median", {"time": "age", "event": "event"})
    assert "time" in " ".join(e.messages)


# Other binding checks -----------------------------------------------------------


def test_missing_required_role():
    e = refused("logrank", TE)
    assert "group" in e.messages[0]


def test_unknown_role():
    e = refused("km_median", {**TE, "covariate": ["age"]})
    assert "covariate" in " ".join(e.messages)


def test_unknown_column():
    e = refused("km_median", {**TE, "group": "arm"})
    assert "'arm'" in " ".join(e.messages)


def test_single_column_role_given_a_list():
    e = refused("km_median", {**TE, "group": ["sex", "ph.ecog"]})
    assert "exactly one column" in " ".join(e.messages)


def test_unknown_and_missing_required_arguments():
    e = refused("rmst", TE, {"taus": 10})
    msg = " ".join(e.messages)
    assert e.reason == "invalid_arguments"
    assert "taus" in msg and "'tau' is required" in msg


def test_bad_na_action():
    e = refused("km_median", TE, na_action="drop")
    assert "na_action" in e.messages[0]


# Search signature ------------------------------------------------------------------


def test_signature_filters_competing_risks_tools_on_lung():
    reasons = filter_reasons(CARDS, signature_from_metadata(LUNG))
    survival = {t: r for t, r in reasons.items() if t.startswith("survival.")}
    assert set(survival) == {"survival.cuminc_at_t", "survival.fine_gray_unadjusted", "survival.cs_hr_unadjusted"}
    assert all("event_type" in r for r in survival.values())
    # Repeated-measures tools (paired, MMRM) need the subject_id and visit marks lung doesn't have.
    repeated = {t for t, c in CARDS.items() if {"subject_id", "visit"} <= set(c["data_roles"]["required"])}
    assert repeated and all("subject_id" in reasons[t] and "visit" in reasons[t] for t in repeated)
    # Other categorical tools need typed roles lung can't fill as distinct columns
    # (a binary or ordinal outcome plus a factor group or exposure).
    categorical = {t for t in reasons if t.startswith("categorical.") and t not in repeated}
    assert all(r.startswith("needs") for t, r in reasons.items() if t in categorical), reasons
    assert set(reasons) == set(survival) | repeated | categorical
