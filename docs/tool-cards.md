# Tool cards

> Status: **draft v0.1**. This format is meant to change once real cards push back on it.

A **tool** is one validated configuration of an analysis function. A **tool
card** is the YAML file that defines it. The card is the single source of
truth for:

- **retrieval**: what `search_tools` embeds, filters on and ranks
- **gating**: what `run_tool` checks before running anything
- **execution**: the call template the worker fills in
- **interpretation**: what the agent is told about the output
- **validation**: the golden tests run in CI
- **the knowledge graph**: the typed references (estimand, assumptions,
  redirects) that make up the guardrail graph, compiled from the cards

Cards live at `toolkits/<toolkit>/<tool>.yaml`. The tool ID is
`<toolkit>.<tool>`.

## Granularity rule

**Split on the estimand plus the method. Everything else is an argument or a
precondition.**

| Axis | Treatment | Example |
| --- | --- | --- |
| What is estimated or tested | Separate tool | median survival vs. HR vs. S(t) vs. RMST |
| Method with a different interpretation | Separate tool | KM vs. Aalen-Johansen; log-rank vs. Peto-Peto weighting |
| Adjusted vs. unadjusted | Separate tool | An adjusted HR is a conditional estimand |
| Stratification | Argument | `strata` on `logrank` |
| Test statistic variant | Argument | Wald / LRT / score on Cox |
| Sidedness | Argument, plus a precondition | One-sided only when there are 2 groups |
| Overall vs. by-group | Argument (optional role) | `group` is optional on `km_median` |
| X/Y data types | Precondition / filter | Comes from the dataset schema, not the tool |

**Tie-breaker:** if two configurations would share the same interpretation
guide, they are one tool.

## Fields

| Field | Required | Purpose |
| --- | --- | --- |
| `id` | yes | `<toolkit>.<tool>`; stable, never reused |
| `version` | yes | Semver for the card. Any change to `call`, defaults or outputs is a minor bump at least |
| `status` | yes | `draft`, `validated` or `deprecated` |
| `title` | yes | Short human name |
| `toolkit` | yes | Toolkit / environment module (e.g. `survival`) |
| `estimand` | yes | `concept` (local vocabulary ID), `stato` (ontology ID, may be `null` until mapped), `summary` |
| `method` | yes | `concept`, `stato`, `name`, `package`, `function` |
| `description` | yes | Retrieval text. Written for someone searching, not for someone reading docs |
| `aliases` | no | Extra retrieval terms (OS, PFS, "time to event", "Kaplan Meier") |
| `when_to_use` | yes | Bullet list |
| `when_not_to_use` | yes | List of `{situation, redirect}`; `redirect` is a tool ID (may be planned / not yet built) |
| `data_roles` | yes | `required` and `optional` role lists, from the shared role vocabulary |
| `arguments` | yes | Non-role parameters: `name`, `type`, `default`, `allowed`, `doc` |
| `na_policy` | yes | For each role the card uses, the allowed `na_action` values (see Decisions). `na_action` itself is a `run_tool` argument common to every tool, not a card argument |
| `preconditions` | yes | Named checks from the check library (below) with `params`, `on_fail` (`refuse` or `warn`), optional `applies_when`, and `message` |
| `assumptions` | yes | Concept IDs (e.g. `non_informative_censoring`), each with `checked_by` (tool ID or `null` if not testable) |
| `call` | yes | R (or Python) template. `{role}` and `{arg}` placeholders. This is also what the exported script contains |
| `outputs` | yes | Output columns: `name`, `type`, `doc` |
| `interpretation` | yes | `guide` (how to read and report) and `pitfalls` |
| `follow_ups` | no | Tool IDs the agent should consider next, with a reason |
| `golden_tests` | yes | See below |
| `environment` | yes | Package versions the card was validated against |
| `runtime` | no | Runtime the worker runs the tool in; default `r`, the only one so far. A worker without the named runtime answers `error: unsupported_runtime` and starts no process |
| `open_questions` | no | Unresolved design decisions for this card |

## Data roles (to agree with the data-onboarding work)

Cards refer to **roles**, never to column names. There are two kinds:

- **Column roles** say what a column *is* (a time, an event indicator, a
  subject ID). They are recorded once, at registration, with facts such as
  `n_missing`.
- **Analysis roles** say what a column *does* in one call (`group`,
  `strata`, `covariate`). They are bound per `run_tool` call, so the same
  column can be a group in one analysis and a covariate in the next.

The roles below are a first proposal:

| Role | Meaning | Contract the data layer guarantees |
| --- | --- | --- |
| `time` | Follow-up time | numeric, `>= 0`, unit recorded in the schema |
| `event` | Event indicator | integer `{0, 1}`, **1 = event**. Sources coded otherwise (ADaM `CNSR` 1 = censored; `survival::lung` 1/2) are converted by a declared, logged derivation |
| `event_type` | Competing-risks status | factor: censored + 2 or more event types |
| `group` | Comparison groups | factor; reference level declared |
| `exposure` | Predictor of interest in a regression model | factor (reference level declared) or numeric (unit recorded in the schema) |
| `strata` | Stratification factor(s) | factor(s) |
| `covariate` | Adjustment variable(s) | numeric or factor |
| `subject_id` | Unit of analysis | unique per row for single-record survival data |

## Dataset metadata v2 (pending Tucker's review)

> **Status: pending review by Tucker** (data onboarding owns this contract).
> Added in v0.2 so that datasets with hundreds of columns stay usable.

Each column in a worker's dataset metadata (`metadata.json`, sent in the
worker hello) has, in addition to v1's `name`, `type`, `role`, `n_missing`
and `integer_valued`:

| Field | When | Meaning |
| --- | --- | --- |
| `label` | when known | A human description of the column. It comes from the dataset spec's `labels:` map, or else from a `label` attribute on the source column (as set by haven or Hmisc). It is read before attributes are stripped, so it does not change the data hash. |
| `n_levels` | every factor | The number of levels. |
| `levels` | factors with `n_levels <= 50` | The levels, in order. |
| `levels_truncated` | factors with `n_levels > 50` | `true`; `levels` is left out. |

The 50-level cap only limits what metadata lists. No check refuses a
binding because of its level count; cards that need a level limit keep
their own `n_levels` precondition.

How the server uses it:

- `check_status` returns a catalog only: per dataset its id, worker,
  description, `n_rows`, `n_columns`, hash and `role_columns`
  (role → column). It lists no other columns.
- `describe_dataset(dataset_id, query=None, columns=None, k=20)` gives
  columns. With no filter it lists all columns of a dataset with up to 50
  of them, and only the role columns above that, with a message. `query`
  ranks columns by BM25 over name + label (the tokenizer `search_tools`
  uses). `columns` looks up exact names and reports `unknown` ones.
- `search_tools` results carry `eligible_columns` (role → up to 20 column
  names that pass the same type rules as `run_tool`) and `n_eligible`
  (role → full count). Column roles list the column marked with that role;
  marked columns are not offered for analysis roles.

## Check library (preconditions)

Preconditions use named checks so they are testable and readable by the
search filter. They are never free-form code.

| Check | Params | Meaning |
| --- | --- | --- |
| `min_events` | `min`, `per` (`overall` or a role) | At least `min` events |
| `n_levels` | `role`, `min`, `max` | Number of levels of a factor role |
| `median_reached` | `per` | KM curve crosses 0.5 (warn: median not estimable) |
| `event_binary` | — | `event` is `{0, 1}` |
| `time_nonnegative` | — | `time >= 0` |
| `within_followup` | `arg`, `per` | The time-point argument (`times`, `tau`) is no later than the last observed time in every group |
| `min_at_risk` | `arg`, `min` | At least `min` subjects still at risk at the time-point argument in every group |
| `events_per_parameter` | `min` | Events per estimated model coefficient is at least `min` |
| `cause_has_events` | — | The `cause` argument is a non-censoring level of `event_type` with at least one event |

Missing values are not a precondition check. `run_tool` handles them for
every tool from the card's `na_policy` and the call's `na_action` (see
Decisions).

## YAML gotcha

Cards are parsed as YAML 1.1 by common tools (e.g. R's `yaml`), where
unquoted `n`, `y`, `yes`, `no`, `on` and `off` are booleans, even as keys.
Never use them as keys or bare values: use `n_subjects`, `min`, etc.

## Golden tests

Each test names a public dataset, how roles map to columns (including any
derivation), the arguments, the expected values and a tolerance. `source`
says where the expected values come from:

- `self`: produced by the same package. This catches regressions only; it is
  **not** independent validation.
- `cross_package`: the same value from an independent implementation in
  another package (e.g. `cmprsk::cuminc` vs. `survival::survfit`). This
  catches implementation bugs but not a wrong choice of method. The test
  names the other call in `cross_check`.
- `published` / `sas` / `textbook`: independent reference. A card cannot
  reach `status: validated` without at least one `cross_package`,
  `published`, `sas` or `textbook` test.

A test may also expect a refusal instead of values:
`expected: {status: needs_decision, reason: missing_values}`.

## Decisions

- **Defaults follow the underlying package** (decided 2026-12-04). Where
  they differ from SAS (e.g. `survfit` `conf.type = "log"` vs. SAS log-log;
  `coxph` Efron ties vs. SAS PHREG Breslow), the card documents the SAS
  equivalent in the argument's `doc`, and the golden tests cover both
  settings.

- **Missing data is decided per call, never silently** (decided 2026-12-04).
  - Dataset registration records *facts* per column (e.g. `n_missing`), not
    policy.
  - `run_tool` checks only the columns bound in that call.
  - Tools take an `na_action` argument, default `refuse`. On NAs, `run_tool`
    returns `status: needs_decision` with per-column, per-group missing
    counts and the allowed options; the agent re-calls with an explicit
    choice. Any rows dropped are reported in the output, the provenance log
    and the exported script (as an explicit filter step).
  - Each card declares the allowed `na_action` values per role in
    `na_policy`. Survival cards allow only `refuse` for `time`, `event` and
    `event_type` (an NA there is a derivation problem, fixed upstream) and
    `[refuse, complete_case]` for `group`, `strata` and `covariate`.

## Planned

- **Named analysis populations** (ITT, safety, complete-case sets, ...)
  declared once and referenced by many analyses, so sample sizes stay
  consistent across a session. Sits above `na_action`; overlaps with data
  registration.

## Open questions
- **Card schema format.** Plain YAML now; LinkML later could generate JSON
  Schema for validating cards *and* SHACL/OWL for the knowledge graph.
- **Concept vocabulary.** Local IDs for now; map to STATO where terms exist.
