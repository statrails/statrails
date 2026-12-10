# Registering your data

A worker serves the datasets listed in a **datasets file** (YAML). Each entry
says where the data comes from, how to shape it (filter, derive, pivot,
levels) and which columns play which role (time, event, subject, visit). The
worker prepares every entry into the format in
[data-contract.md](data-contract.md) before it connects. The raw data never
leaves your machine; the server sees column metadata only (see "What reaches
the server" below).

Every dataset is either **draft** (no person has checked the registration)
or **confirmed**. Runs on a draft dataset carry a warning, and the audit
card records the status.

## Walkthrough

```sh
statrails data init trial/adtte.xpt         # 1. a draft entry, profiled from the file
# 2. edit ~/.statrails/datasets.yaml: roles, steps, labels, views
statrails data check                        # 3. prepare afresh; review what it prints
statrails data confirm adtte --by "A. Allen" # 4. record that a person checked it
statrails worker connect --token ...        # 5. serve it
```

**1. `statrails data init FILE [--id ID] [--datasets FILE]`** reads the file
(CSV, parquet, SAS `.xpt`/`.sas7bdat`, SPSS `.sav`, Stata `.dta`, Excel),
and **appends** an entry to the datasets file as text, so your comments and
layout stay as they were. The entry has:

- the source path (relative to the datasets file when it is inside its folder);
- the inferred levels of text columns, commented out, so you can set their order;
- suggested roles, commented out (`# column_roles: {subject_id: USUBJID, time: AVAL, event: CNSR}`).

Labels stored in SAS, SPSS and Stata files are used as they are. `init`
refuses an id that is already in the file, and never edits the demo file
shipped with the worker. It then runs `check` on the new entry.

**2. Edit the entry.** See "The datasets file" below.

**3. `statrails data check [ID...]`** prepares the datasets afresh and prints,
per dataset:

- any problem (a SQL error, a role contract, a type the contract refuses),
  naming the dataset, the step and the expression;
- each derived column against the columns it reads: a cross-tab when they
  have at most 20 values each, otherwise the range and 5 sample rows;
- each factor's levels and where they came from (`declared` by a
  `levels:` step, kept from the `source`, or `inferred` and sorted);
- for a draft, what still needs a person.

**4. `statrails data confirm ID [--by NAME]`** stores the dataset's recipe
hash in `<datasets file>.confirmations.json` (for `datasets.yaml`,
`datasets.confirmations.json`) beside it. The recipe hash covers the entry,
the source file's bytes (or the R package version for `pkg::name`
sources) and its parent's recipe. **Any later change makes the dataset draft
again**, with the note "changed since confirmed".

**5.** `statrails worker connect` serves the datasets file. `statrails data
list` shows every dataset with its status, rows, columns and source.

### Which datasets file

Every command takes `--datasets FILE`. Without it: `$STATRAILS_DATASETS`, then
`~/.statrails/datasets.yaml` if it exists, then the demo file shipped with
the worker (`lung`, `mgus2`, `sleep`, ...). `data init` with neither creates
`~/.statrails/datasets.yaml`; from then on the worker serves that file
instead of the demo datasets.

### Profiling in chat

Once the worker is serving a dataset, ask Claude to help finish it. The tool
`profile_dataset(dataset_id)` runs on your machine and returns:

- a summary of each column (missing and distinct counts; category counts;
  5-number summaries);
- **findings**, most with a suggested edit:

| Finding | Meaning |
| --- | --- |
| `role_suggestion` | No roles are set; guesses from the column names. |
| `event_coding` | A censoring flag (inverted) or a 1/2 status. |
| `duplicate_subject` | Subjects repeat; names the column that tells the rows apart. |
| `sentinel` | -99, -999, 999, 9999, `.`, `NA` or blank text, often meaning missing. |
| `date_text` | Dates stored as text. |
| `coded_numeric` | A few whole values that may be category codes. |
| `inferred_levels` | A factor whose level order was guessed. |
| `constant`, `all_missing` | A column with one value, or none. |
| `time_negative` | A time-like column with negative values. |

- the "needs a person" list of `data check`, and a check of each derived column.

Findings are heuristics from names and values: check each against the data's
documentation. The tool changes nothing. In a suggestion, lines starting with
`- ` are steps (they go under the entry's `steps:`); other lines are keys of the
entry. After editing, run `statrails data check` and `data confirm`, then
restart the worker (it serves the data it prepared when it started).

It profiles served datasets only (profile before setting `serve: false`) and
takes no file paths. With more than 50 columns it summarises 50 (role columns
first); pass `columns` to see others. A worker from before this feature
answers `worker_outdated`: update it.

## The datasets file

```yaml
datasets:
  adtte:                      # an id: lower case, digits, underscores
    description: ADaM time-to-event, all parameters
    source: data/adtte.xpt    # relative to this file
    na_values: ["."]          # values read as missing, every column
    serve: false              # prepared (views need it), not offered to the server

  os:
    from: adtte               # a view: starts from adtte's prepared data
    description: Overall survival
    steps:
      - filter: "PARAMCD = 'OS'"
      - derive:
          event: "1 - CNSR"
          time_months: "AVAL / 30.4375"
      - levels: {TRT01P: [Placebo, "Drug 10mg", "Drug 20mg"]}
      - select: [USUBJID, TRT01P, time_months, event]
    labels: {time_months: "Time to death or censoring (months)"}
    column_roles: {subject_id: USUBJID, time: time_months, event: event}
```

| Key | Meaning |
| --- | --- |
| `source` | A data file; an R script `prep.R` or a Python script `prep.py` whose value or `data` is a data frame; an R package dataset `pkg::name`; or an inline R expression. |
| `from` | Instead of `source`: a view of another dataset (after that dataset's own steps). Views can chain; cycles are refused. |
| `na_values` | A list (every column) or a map `{column: [values]}`. Text columns compare as text, numbers as numbers. |
| `steps` | Applied in order. `filter: SQL`, `derive: {column: SQL}`, `pivot_longer: {...}`, `levels: {column: [levels]}`, `select: [...]`, `drop: [...]`, `na_values: ...`. |
| `labels` | `{column: label}`; overrides labels from the file. |
| `column_roles` | `{role: column}` for `time`, `event`, `event_type`, `subject_id`, `visit`. Their contracts are checked at preparation (event 0/1, time ≥ 0, one row per subject or per subject and visit, ...). |
| `serve` | `false` keeps the dataset off the server. |
| `derive` (top level) | An R `{column: expression}` map. Only for R sources (`pkg::name`, inline R); file sources use SQL `steps`. |

**Quote yes/no levels.** YAML reads unquoted `yes`, `no`, `on`, `off`, `true`
and `false` as booleans. Write `levels: {smoke: ['no', 'yes']}`; unquoted
boolean levels are refused.

**Factors.** A text column becomes a factor when a `levels:` step declares
it, when the source carries levels (R factors, labelled SAS/SPSS values read
by `prep.R`, parquet categoricals, polars Enums), or by inference: at most 20
distinct values, and the column is not ID-like (the name ends in `id` or
holds `subjid`, `name`, `email`, `comment`, `text`, or more than half its
values are distinct). The `subject_id` column is never inferred. Inferred
levels are sorted (C order): set the order you want with a `levels:` step.
A derive or pivot on a column drops the source's levels for it.

## SQL cookbook

Steps use polars SQL. Column names with spaces or capitals that clash with
keywords go in double quotes; text values in single quotes.

| Task | Step |
| --- | --- |
| ADaM censor flag to event | `derive: {event: "1 - CNSR"}` |
| `status` 1/2 to event 0/1 | `derive: {event: "CASE WHEN status = 2 THEN 1 ELSE 0 END"}` |
| Recode to labels | `derive: {sex: "CASE WHEN sex = 1 THEN 'Male' ELSE 'Female' END"}` then `levels: {sex: [Male, Female]}` |
| Text dates to days | `derive: {days: "DATEDIFF('day', DATE(RANDDT), DATE(EVENTDT))"}` |
| Dates in another format | `DATE(VISITDT, '%m/%d/%Y')` |
| PFS: first of progression or death | `derive: {pfs_day: "LEAST(PD_DAY, DEATH_DAY)"}` (see the note) |
| Missing to a value | `COALESCE(DOSE, 0)` |
| One endpoint of many | `filter: "PARAMCD = 'OS' AND SAFFL = 'Y'"` |
| Wide visits to long | `pivot_longer: {columns: "FEV1_*", names_to: visit, values_to: FEV1, names_pattern: 'FEV1_(V\d+)'}` then `levels: {visit: [V1, V2, V3]}` |

Notes:

- **Dates.** Polars has no `CAST(text AS DATE)`; use `DATE(col)` (ISO
  `YYYY-MM-DD`) or `DATE(col, format)`. CSV dates are read as text on
  purpose (01/02/2024 is ambiguous). Subtracting two dates gives a duration,
  which the contract refuses; use `DATEDIFF('day', start, end)`, which is
  `end - start` in days.
- **`LEAST` / `GREATEST` skip nulls**: `LEAST(NULL, 40)` is 40. For PFS that
  is usually what you want (no progression → death day), but a subject with
  both missing gets null, and a subject censored before an unobserved event
  needs its own `CASE`. Check the cross-tab in `data check`.
- **Numbers from SAS are doubles.** `1 - CNSR` gives 0.0/1.0; a column with
  the `event` role is stored as an integer when all its values are whole.
- `pivot_longer` keeps rows in subject order, then the column order;
  `names_pattern` takes one capture group. Mixed integer and decimal columns
  are pivoted as decimals; text and numbers must be made the same first.

## What reaches the server

- **The worker hello** (`metadata.json`): per dataset its id, description,
  `file:<file name>` (never a path) and the file's sha256, row count, hash,
  status and recipe hash; per column its name, label, type, role, missing
  count, and the levels of factors with at most 50 levels. ID-like and
  free-text columns list no values.
- **Each run result** carries the exported `prep.py`, which contains the
  recipe: the step text (including any literals in `filter` and `derive`),
  the full level lists, and, for R sources, the R expression or `prep.R`
  script. Do not put sensitive values in steps. For sensitive data, use
  local mode only.
- **Each `profile_dataset` answer** carries aggregates: missing and distinct
  counts; factor counts and derived-column cross-tab cells, with counts below
  5 shown as `<5`; for numbers a 5-number summary (none for fewer than 10
  values); the text of derive steps; and in suggestions the category names,
  codes or placeholder values concerned. No values of identifiers or free
  text. Cross-tabs and code lists are sent only for values that recur.
  **Hiding small counts does not make a dataset anonymous**: a single hidden
  count can be worked out from the other counts and the row total. The server
  does not store the answer; its event log records only the dataset id, the
  status and the number of findings.

## Exported runs: `prep.py` + `script.R`

`export_run(run_id)` returns two scripts:

1. **`prep.py`** rebuilds `data.parquet` and `contract.json` from the source.
   It is standalone (polars, pyreadstat for SAS/SPSS/Stata, fastexcel for
   Excel; `Rscript` for R sources; no StatRails install). Run it as
   `python prep.py [SOURCE] [--out DIR]`; SOURCE defaults to the source's
   file name beside the script. It refuses a source whose sha256 differs
   from the one the run used, and writes nothing unless the rebuilt data
   has the run's hash.
2. **`script.R`** reads `data.parquet` + `contract.json` from its directory,
   stops if the data hash differs, and recomputes the result.

If you only have R, skip `prep.py`: `statrails data export ID DIR` copies the
worker's prepared `data.parquet` and `contract.json` into DIR; put
`script.R` beside them.

`prep.py` is also the name of a Python source script. Keep your own
`prep.py` (a `source:`) and an exported one in different folders.
