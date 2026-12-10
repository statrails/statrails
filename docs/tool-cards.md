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
| `data_roles` | yes | `required` and `optional` role lists, from the shared role vocabulary; optional `types` (role → type or list of types, see [Role types](#role-types)) and `paired: true` (see [Paired data](#paired-data)) |
| `subtools` | no | Tool IDs this tool runs with `run_subtool()` (a composing tool; see [Composition](#composition)). Must agree with the subtools its R file registers |
| `arguments` | yes | Non-role parameters: `name`, `type`, `default`, `allowed`, `doc` |
| `na_policy` | yes | For each role the card uses, the allowed `na_action` values (see Decisions). `na_action` itself is a `run_tool` argument common to every tool, not a card argument |
| `preconditions` | yes | Named checks from the check library (below) with `params`, `on_fail` (`refuse` or `warn`), optional `applies_when`, optional `redirect` (a tool ID to use instead when the check fails), and `message` |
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

| Role | Kind | Meaning | Contract / accepted types |
| --- | --- | --- | --- |
| `time` | column | Follow-up time | numeric, `>= 0`, unit recorded in the schema |
| `event` | column | Event indicator | integer `{0, 1}`, **1 = event**. Sources coded otherwise (ADaM `CNSR` 1 = censored; `survival::lung` 1/2) are converted by a declared, logged derivation |
| `event_type` | column | Competing-risks status | factor: censored + 2 or more event types |
| `subject_id` | column | Unit of analysis | no missing values; unique per row, or unique per (subject, visit) when the dataset also marks `visit` |
| `visit` | column | Time point of a repeated measurement | factor whose **level order is the time order**; no missing values |
| `outcome` | analysis | The measured response (non-survival tools) | no default type: each card declares it in `data_roles.types` |
| `group` | analysis | Comparison groups | `factor` (reference level declared) |
| `exposure` | analysis | Predictor of interest in a regression model | `factor` or `numeric` |
| `strata` | analysis | Stratification factor(s) | `factor` or `integer_valued` |
| `covariate` | analysis | Adjustment variable(s) | `factor` or `numeric` |
| `person_time` | analysis | Exposure time for event rates (offset in rate models) | `numeric`; cards check `> 0` with the `positive` check |
| `variable` | analysis | The column(s) a descriptive tool summarizes (TK4) | no default type: each card declares it; takes one or more columns (see below) |

Column roles are marked on the dataset (`column_roles:` in the worker's
datasets file, see [data-registration.md](data-registration.md)) and their
contracts are checked when it is prepared (`statrails.data.roles`); a
binding must use the marked column. Analysis roles take unmarked columns
only.

> **`subject_id` / `visit` contracts: MVP contract, Tucker to revise** (data
> onboarding owns the data interface).

**Multi-column roles.** `covariate`, `strata` and `variable` take a list of
columns (`roletypes.MULTI_COLUMN_ROLES`, R `MULTI_ROLES`); every other role
takes exactly one. Types are checked per bound column, and the server sends
every column of a multi-column role to the worker. A card can bound the
number of columns with the `n_columns` check (e.g. correlation needs at least
2). `variable` is also an **endpoint role**: it can take several of a
question's endpoint columns (see [Endpoint roles](#endpoint-roles)).

**One column, one role.** A call may not bind the same column to two roles
(e.g. `exposure` and `covariate`); `run_tool` returns `invalid_roles` (checked
on the server and again in R). The search filter applies the same rule: the
required analysis roles must be fillable by *distinct* eligible columns.

### Role types

An analysis role accepts columns of **named types**, not R classes. The
vocabulary (`src/statrails/roletypes.py`, mirrored on vectors by `ROLE_TYPES`
in `runtime/R/common.R`; `tests/test_roletypes.py` checks the two agree on a
shared fixture table):

| Type | A column has it when |
| --- | --- |
| `numeric` | its metadata type is `numeric` or `integer` |
| `integer_valued` | it is numeric and every non-missing value is a whole number (metadata `integer_valued: true`). This is **not** the metadata type `integer`, which means R integer storage: `c(1, 2)` is `integer_valued` but stored as `numeric` |
| `factor` | it is a factor |
| `binary` | it is a factor with exactly 2 levels, a logical, or a numeric column whose values are all 0 or 1 (metadata `integer_valued`, `min >= 0`, `max <= 1`). Logical outcomes become 0/1 before the tool runs |
| `count` | it is integer-valued with `min >= 0` |
| `ordinal` | it is a factor with 3 or more levels; the declared level order is the order. The type cannot tell whether that order is meaningful (a nominal factor passes), so ordinal cards say so in their pitfalls |

Numeric `binary` and `count` need the metadata's `min`/`max`, which are left
out for an all-missing column or one with an infinite value; such a column
has neither type. Level counts come from `n_levels` or `levels` (a list in
metadata, a number in search signatures).

Defaults are in the table above. A card overrides a role's types, or declares
them for a role with no default, in `data_roles.types`:

```yaml
data_roles:
  required: [outcome, group]
  optional: [covariate]
  types:
    outcome: numeric
    covariate: [factor, numeric]
```

**Binary outcomes and `outcome_level`.** Cards with a `binary` outcome take an
`outcome_level` argument: the level counted as the event or response. Its
default is the second level of a factor, or `1` for a 0/1 column. It is
unrelated to the survival `event` role. `run_request` refuses an
`outcome_level` that isn't a level of the outcome (`invalid_arguments`)
before any check runs; `outcome_event()` in `common.R` computes the indicator
for tools and checks (and is inlined into exported scripts by
`script_outcome_event()`).

Loading a card fails if a role it uses has neither a default nor a declared
type, if a type name is unknown, or if `types` names a role the card doesn't
use or a column role. The server checks bindings against the metadata; R
checks them again on the vectors in `check_role_types`, **after**
character/logical group-like columns are coerced to factors (so such a
column is converted with a warning, not refused).

### Repeated measures

If a dataset marks a `visit` column, it has several rows per subject. A tool
whose card doesn't use the `visit` role assumes one row per subject, so:

- `run_tool` refuses it with `reason: repeated_measures` before any job is
  sent, and lists the tools that take `visit` (from the same toolkit if any)
  in `alternatives`;
- `search_tools` lists it under `filtered_out` with a reason starting
  `repeated_measures:`.

To run such a tool on one visit, register a dataset with one row per subject.

A card may take `visit` as an **optional** role (TK4: `summary_continuous`,
`summary_categorical`): bound, its summaries are per visit (× group), never
pooled across visits. Such a card is not filtered out on a visit dataset, but
a run that leaves `visit` unbound there is refused with
`reason: repeated_measures` (server, and again in R, which gets the dataset's
`column_roles` from the worker), so visits are never pooled silently.

### Endpoint roles

A card's **endpoint roles** are `outcome`, `time`, `event`, `event_type`
and `variable`:
the roles that hold what a question measures (`roletypes.ENDPOINT_ROLES`).
Every other role is a predictor or design role: `group`, `exposure`,
`covariate`, `strata`, `subject_id`, `visit`, and a rate's `person_time`.

`search_tools` takes an optional `endpoint_columns` (1–3 column names): the
column(s) the question is about. A card passes the endpoint filter iff

1. it has no endpoint role (the filter has no opinion on it), or
2. the named columns can be given **distinct** endpoint roles of the card,
   each column a candidate for its role by the usual role rules (a marked
   column fills only its own column role; `outcome` takes unmarked columns
   of the card's outcome type). A multi-column endpoint role (`variable`)
   can take several of the columns, up to its `n_columns` max.

So `[OS_MONTHS, OS_EVENT]` (time + event marks) keeps survival cards and
drops continuous ones, and `[AGE]` drops survival cards. Cards that fail are
listed under `filtered_out` with a reason starting `endpoint:`; a card that
also fails the data filter shows its data reason. Without
`endpoint_columns`, search is unchanged.

**Limit: continuous vs count.** A whole-number column with min >= 0 (e.g.
AGE) is a candidate for a count outcome as well as a numeric outcome, so
`[AGE]` leaves continuous and count/rate cards both eligible, and word
ranking (BM25) still decides between them. The filter guarantees only the
survival vs non-survival split.

`evals/retrieval/check_evals.R` mirrors this rule; keep the two in step.

### Paired data

Paired data is registered **long** (`subject_id` + `visit`), never as two
outcome columns. A card opts in with `data_roles.paired: true`. Loading the
card checks that it requires `subject_id`, `visit` and `outcome`, uses no
other analysis role except an optional `group` (TK4, e.g. a shift table by
arm), and has a `levels` argument (the two visit levels to pair).

`run_request` pairs the data before preconditions and the tool run:

1. `levels` defaults to both visit levels when `visit` has exactly two;
   otherwise it is required. It must name two different levels, earlier
   first (visit level order). The server checks it against the metadata
   levels (`invalid_arguments`).
2. Missing `subject_id` or `visit` values anywhere in the bound data are
   refused (`missing_values`) whatever the `na_policy`: they are the
   pairing keys. Then only rows at the two visits take part, including in
   the missing-value handling.
3. The `na_policy` runs as usual.
4. `pair_rows()` gives one row per subject: the `subject_id` column, then the
   outcome at `levels[1]` and at `levels[2]`, in columns named by those
   levels. Tools compute **`levels[2] - levels[1]` (later minus earlier)**.
5. A subject without a row at both levels:
   - with `na_action: refuse` → `needs_decision`, `reason: incomplete_pairs`,
     with `incomplete_pairs: {n_subjects, n_rows, n_missing_by_level}`;
   - with `complete_case` → dropped (allowed only if `na_policy.outcome`
     includes `complete_case`; otherwise `refused`).

With `group` bound, `pair_rows()` carries the group column (after the
subject column). A subject whose group differs between the two visits is
refused (`invalid_data`).

Paired counts are in **subjects**: `n_used` is the number of pairs (the tool
reports `n_model` = pairs), and `n_dropped` is the number of subjects with a
row at either paired visit that did not end up in a pair, whether the row
was dropped for a missing outcome or was never there. The exported script
inlines `pair_rows()`.

## Dataset metadata v2

> **Status: MVP contract, Tucker to revise** (data onboarding owns this
> contract). Added in v0.2 so that datasets with hundreds of columns stay
> usable. The prepared data itself (types, missing values, levels, hash v2)
> is specified in [data-contract.md](data-contract.md).

Each column in a worker's dataset metadata (`metadata.json`, sent in the
worker hello) has, in addition to v1's `name`, `type`, `role`, `n_missing`
and `integer_valued`:

| Field | When | Meaning |
| --- | --- | --- |
| `label` | when known | A human description of the column. It comes from the dataset spec's `labels:` map, or else from a `label` attribute on the source column (as set by haven or Hmisc). It is read before attributes are stripped, so it does not change the data hash. |
| `n_levels` | every factor | The number of levels. |
| `levels` | factors with `n_levels <= 50` | The levels, in order. |
| `levels_truncated` | factors with `n_levels > 50` | `true`; `levels` is left out. |
| `levels_source` | every factor | `declared` (a `levels:` step), `source` (kept from the source) or `inferred` (sorted). |
| `min`, `max` | numeric columns with at least one non-missing value, all finite | The smallest and largest non-missing value. Read by the `binary` and `count` role types; search signatures carry them too. **Added for TK3; pending Tucker's sign-off.** |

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
| `n_columns` | `role`, `min`, `max` | Number of columns bound to a multi-column role. Search eligibility reads an unconditional `min` (a card needing 2 columns is eligible only with 2 eligible columns), and the endpoint filter its `max` |
| `median_reached` | `per` | KM curve crosses 0.5 (warn: median not estimable) |
| `event_binary` | — | `event` is `{0, 1}` |
| `time_nonnegative` | — | `time >= 0` |
| `within_followup` | `arg`, `per` | The time-point argument (`times`, `tau`) is no later than the last observed time in every group |
| `min_at_risk` | `arg`, `min` | At least `min` subjects still at risk at the time-point argument in every group |
| `events_per_parameter` | `min` | Events per estimated model coefficient is at least `min`. For a binary `outcome` the count is the rarer outcome level, min(events, non-events) |
| `cause_has_events` | — | The `cause` argument is a non-censoring level of `event_type` with at least one event |
| `min_n` | `role` (optional), `min`, `per` (`overall` or a role) | At least `min` non-missing values of `role` (rows, without a role) overall or in every level of `per` |
| `nonzero_variance` | `role`, `per` | The numeric `role` has a standard deviation > 0 (and n ≥ 2) overall or in every level of `per` |
| `n_per_parameter` | `min` | Rows per estimated model coefficient (from `exposure`, `group` and `covariate`, as `events_per_parameter`) is at least `min` |
| `expected_counts` | `min`, `max_share`, `per` (default `group`) | Cochran's rule for the chi-square test on the `outcome` x `per` table: every expected count is at least 1 and at most `max_share` of them are below `min` |
| `outcome_both_levels` | `per` | Every level of `per` has at least one row at each binary outcome level (otherwise an OR or RR is infinite or zero) |
| `positive` | `role` | Every non-missing value of `role` is > 0 (e.g. `person_time`) |
| `overdispersion` | `max_ratio` | Pearson chi-square / residual df of a Poisson fit of `outcome` on the bound `exposure`, `group`, `strata` and `covariate` (log `person_time` as offset) is at most `max_ratio` |
| `sparse_strata` | `min_per_stratum`, `per` (optional) | Every stratum (combination of `strata` columns) has at least `min_per_stratum` rows and, with `per`, at least 2 levels of that role |

`applies_when` is an R expression over the roles (the bound column's values,
or `NULL` for a role the card uses but the call doesn't bind) and the
arguments, e.g. `!is.null(person_time)`. A check may name a `redirect`: when
it fails, its `checks[]` entry carries `redirect` (and a refusal's response
does too), so the agent can switch tools without parsing the message.

On paired data (see [Paired data](#paired-data)) a check's `outcome` role
means the paired difference `levels[2] - levels[1]`.

Missing values are not a precondition check. `run_tool` handles them for
every tool from the card's `na_policy` and the call's `na_action` (see
Decisions).

## Declared package functions (`calls`)

Each `runtime/R/tools/<tool>.R` registers its function with
`register_tool(id, fn, calls = ..., script = ...)`. `calls` names the package
functions (`pkg::fn`) that compute the reported estimate; `run_request`
traces them while the tool runs and refuses the result
(`implementation_mismatch`) if a required one was not called.

- A character vector: every call is required on every run (all survival
  tools).
- A named list `pkg::fn -> condition`: `NULL` means always required; a string
  is an R expression over the card's roles (`NULL` when unbound) and the
  resolved arguments, e.g. `"method %in% c('scas', 'mn')"` or
  `"!is.null(strata)"`. The call is required exactly when it is `TRUE`.

The response's `implementation.calls` lists the calls that applied to the run
(the exported script loads only their packages); a tool with conditional calls
also reports `implementation.not_applicable`. `run_tool.R --describe` lists
each tool's `calls` and, for conditional ones, `conditions`.

## Composition

A **composing tool** computes nothing itself: it runs other registered tools
(its **subtools**) in the same R process and assembles their outputs, so its
numbers are exactly theirs (one owner per estimand). The baseline table
(`descriptive.baseline_characteristics`) is the first; the missing-data
toolkit (TK5) extends the mechanism. This section is the contract.

**Declaring.** The R file registers
`register_tool(id, fn, calls = NULL, script = NULL, replace = FALSE, subtools = NULL)`.
`subtools` is a character vector of tool IDs, or a named list
`id -> condition` with the same condition semantics as `calls` (an R
expression over the card's roles and resolved arguments; `NULL` = always).
`calls` may be empty only when `subtools` is not. The card lists the same IDs
in `subtools:` (tests check the two agree), so the knowledge graph and docs
see the composition edges. `run_tool.R --describe` lists `subtools` and, for
conditional ones, `subtool_conditions`.

**Running.** Inside the tool function:

```r
run_subtool(id, data, roles, args = list(), na_action = "refuse")
# -> list(outputs = data.frame,
#         record = list(tool_id, card_version, roles, calls, checks, n_used, n_dropped, n_calls, warnings))
```

`run_subtool` runs the subtool as `run_request` would, without script,
provenance or JSON rendering: its card (cached per process, keyed on the
normalized `cards_dir` and the tool ID), `validate_roles` +
`check_role_types`, its own `na_policy` with the `na_action` passed, its own
preconditions, its declared calls traced and the required-calls check, and
the `n_model` check. `id` must be a declared subtool of the running tool.

**`na_action` rule.** The composing tool chooses each subtool's
`na_action`. In summary-style composition (the baseline table), a
summarizing subtool gets the parent's `na_action` and an inferential subtool
(a test, an SMD) gets `complete_case` on the rows it is passed, so it uses
that variable's complete rows and reports its own n (`record$n_used`,
`record$n_dropped`). A composing tool that guarantees complete data (for
example, one passing imputed data sets) passes `"refuse"`, so a leftover
missing value surfaces as an error instead of being dropped. The running
request's `na_action` is `run_na_action()`.

**Tracing.** Subtool calls are traced inside the parent's trace window
(nested tracing). The parent's and the subtool's declared calls must be
**disjoint**: `run_subtool` raises `invalid_tool` naming the overlapping
calls otherwise. A subtool's undeclared helper calls are not seen by the
parent's tracer unless the parent declares them.

**Response.** `run_request` collects the records into
`implementation.subtools`: **one entry per tool ID** (in order of first use)
with `tool_id`, `card_version`, `calls` (the union of the applied calls) and
`n_calls` (repeated calls collapsed and counted). A declared subtool whose
condition holds but that never ran gives `implementation_mismatch`. A
subtool's refusal or error becomes the parent's response (same `status`,
`reason` and extras) with `subtool: <id>`, which the server passes through.
Subtool warnings are added to the parent's, prefixed with the subtool ID.

**Audit card and script.** The audit card records `implementation.subtools`
and cites the subtools' packages (a composing tool with no calls of its own
has no other citations). The exported script pins the packages of the
parent's and the subtools' applied calls. A composing tool's
`script_<tool>(ctx)` inlines subtool templates with
`script_subtool(id, ctx, roles, args, na_action)`, which returns
`list(helpers, code)`; `code` is one `local({...})` expression that repeats
run_subtool's data steps and evaluates to the subtool's `result`. It is not
rendered automatically per call. `ctx$subtool_records` holds the run's
subtool records (with each one's `roles`), so the script can inline the
subtools that actually ran.

## YAML gotcha

Cards are parsed as YAML 1.1 by common tools (e.g. R's `yaml`), where
unquoted `n`, `y`, `yes`, `no`, `on` and `off` are booleans, even as keys.
Never use them as keys or bare values: use `n_subjects`, `min`, etc.

## Golden tests

Each test names a public dataset, how roles map to columns (including any
derivation), the arguments, the expected values and a tolerance. The
dataset is a package dataset (`MASS::birthwt`) or an inline R expression
that builds it, e.g. a published table expanded to one row per subject with
`rep()` (`data.frame(resp = rep(c(1, 0), c(15, 133)))`). Worker datasets
accept the same two forms of `source`, besides files and scripts (MVP
contract, Tucker to revise); exported `prep.py` scripts repeat it verbatim. `source`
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
  - **`available_case`** (TK4) keeps each variable's available values.
    Missing values in a role whose `na_policy` lists `available_case` (the
    descriptive tools' `variable`) are **kept** and passed to the tool, which
    reports `n` and `n_missing` per variable. Missing values in any other
    bound role (e.g. `group`) are handled as under `complete_case`: rows
    dropped, counted in `n_dropped`, refused if that role's policy doesn't
    allow `complete_case`. `n_used` is the rows passed, so the
    `n_model == n_used` check is unchanged. It is `invalid_arguments` for a
    card that lists it for no role; a `needs_decision` response lists it in
    `allowed_na_actions` when the card allows it. The exported script drops
    only the rows the run dropped and says so in a comment.

## Planned

- **Named analysis populations** (ITT, safety, complete-case sets, ...)
  declared once and referenced by many analyses, so sample sizes stay
  consistent across a session. Sits above `na_action`; overlaps with data
  registration.

## Open questions
- **Card schema format.** Plain YAML now; LinkML later could generate JSON
  Schema for validating cards *and* SHACL/OWL for the knowledge graph.
- **Concept vocabulary.** Local IDs for now; map to STATO where terms exist.
