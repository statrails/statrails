# Quickstart (v0.2, localhost)

v0.2 runs the server and one worker on your machine. The server talks MCP to
your AI client; the worker holds the data and runs the tools in R. The server
only ever sees column metadata and tool outputs.

```
Claude Code ──MCP (http://127.0.0.1:8000/mcp)──▶ statrails server ──▶ ~/.statrails/runs/<run_id>/ (audit cards, scripts)
                                                    ▲ WebSocket (ws://127.0.0.1:8000/worker)
                                                    │ the worker dials out
                                              statrails worker ──▶ R from the pixi env (isolated: runtime/R/run_tool.R)
                                                    └─ datasets.yaml → prepared parquet (data stays here)
```

## Requirements

- Python 3.11+
- [pixi](https://pixi.sh) 0.86 or later. It installs the pinned R (4.5.1) and
  packages (`survival` 3.8-6, `survRM2` 1.0-5, `arrow`, `jsonlite`, `yaml`,
  `digest`) from `pixi.lock`; you don't need R on `PATH`.

## Install

From the repository root:

```sh
pixi install --locked                                # the R environment, into .pixi/envs/default
python -m venv .venv
.venv/Scripts/python -m pip install -e ".[dev]"      # Windows
# .venv/bin/python -m pip install -e ".[dev]"        # macOS / Linux
```

This installs the `statrails` command into the virtual environment (activate it, or
call `.venv/Scripts/statrails`).

`survRM2` isn't on conda-forge, so `pixi.toml` adds a second channel,
<https://statrails.github.io/conda-addons>, which hosts a noarch build of it.
The recipe is `recipes/r-survrm2/recipe.yaml`. To rebuild it locally:

```sh
pixi run -e build build-addons     # rattler-build + rattler-index into channels/statrails/
```

### Which R the worker uses

- By default, the pixi env at `.pixi/envs/default` (a **managed** runtime).
  `STATRAILS_R_ENV` points at another installed env.
- `STATRAILS_RSCRIPT=<path to Rscript>` uses any other R instead (an
  **unmanaged** runtime). It keeps that R's own library paths, and audit cards
  record `managed: false` and no lockfile hash.

Either way, the worker starts R with `--no-init-file --no-site-file
--no-environ`, a minimal allowlisted environment, `LC_COLLATE=C`, `TZ=UTC`,
single-threaded BLAS/OpenMP, and a fresh temporary home and working
directory per job.

## 1. Start the server

```sh
export STATRAILS_TOKEN=choose-a-dev-token     # PowerShell: $env:STATRAILS_TOKEN = "choose-a-dev-token"
statrails server                               # MCP at http://127.0.0.1:8000/mcp
```

The server binds to 127.0.0.1 only. Without `STATRAILS_TOKEN` it uses the
development token `statrails-dev` and warns. Every MCP call is appended to
`~/.statrails/logs/events.jsonl`, and every dispatched run writes an audit card
to `~/.statrails/runs/<run_id>/` (`STATRAILS_HOME` moves `~/.statrails`).

## 2. Start a worker

In a second terminal, with the same token:

```sh
statrails worker connect --server ws://127.0.0.1:8000/worker --token $STATRAILS_TOKEN --name laptop
```

The worker describes its R runtime, prepares the datasets declared in
`src/statrails/worker/datasets.yaml` (survival: `lung`, `mgus2`; continuous:
`sleep`, `anorexia`, `fev`; categorical: `birthwt`, `quine`, `wine`) into
`~/.statrails/cache/`, then connects and announces their
metadata and its runtime (worker protocol 2; the v0.2 server refuses v0.1
workers). It reconnects on its own if the server restarts.

Options: `--datasets <file>` for another dataset list (default:
`$STATRAILS_DATASETS`, then `~/.statrails/datasets.yaml` if it exists, then
the shipped demo file), `--cards <dir>` (or `STATRAILS_CARDS`) for another
card directory, `--refresh` to re-prepare. To serve your own data, see
[data-registration.md](data-registration.md) (`statrails data init`).

## 3. Connect Claude Code

```sh
claude mcp add --transport http statrails http://127.0.0.1:8000/mcp
```

The server's MCP instructions tell the agent the flow:

| Tool | What it does |
| --- | --- |
| `check_status` | The dataset catalog: description, rows, number of columns, hash, and the time/event/event_type columns. No column lists. |
| `describe_dataset(dataset_id, query=, columns=, k=20)` | Columns with their labels, types, levels and missing counts. With no filter it lists all columns (up to 50); `query` searches names and labels; `columns` looks up exact names. |
| `profile_dataset(dataset_id, columns=)` | What to review in a dataset (odd codings, repeated subjects, placeholders like -99, text dates), with suggested edits of the datasets file. Read-only. See [Registering your data](data-registration.md#profiling-in-chat). |
| `search_tools(query, dataset_id)` | Candidate tools for the question, each with `eligible_columns` (the columns each data role can bind), plus the tools the dataset can't support. |
| `run_tool(tool_id, dataset_id, roles, args)` | Runs the tool. The response includes a `run_id`. |
| `export_run(run_id)` | The run's audit card and, for ok runs, `prep.py` (rebuilds the data) and a standalone R script. |

## Audit cards and exported scripts

Each `run_tool` call that reaches a worker gets a `run_id` (`ev_` + 16 hex
digits). `export_run(run_id)` returns its audit card,
`~/.statrails/runs/<run_id>/audit.json`:

| Field | Contents |
| --- | --- |
| `run_id`, `created_at`, `statrails` | Run id, time, StatRails version and git commit |
| `tool` | Card id, card version and the card file's sha256 |
| `dataset` | Dataset id, hash (`sha256v2:`, over the canonical form in [data-contract.md](data-contract.md)), source, registration `status` (draft or confirmed) and `recipe_hash` |
| `request` | The roles, args and `na_action` sent |
| `result` | Status, reason, `n_used`, `n_dropped`, precondition checks, warnings, outputs and `outputs_sha256` |
| `implementation` | The package functions the tool declares (`calls`), whether they were `verified`, and their citations |
| `environment` | Runtime, R version, loaded package versions, `managed`, `.libPaths()`, the `pixi.lock` sha256, `matches_card_environment` (with any mismatches) and the isolation settings |
| `worker`, `timings` | Worker name and timings |

- **`outputs_sha256`** is the sha256 of
  `json.dumps(outputs, sort_keys=True, separators=(",", ":"), ensure_ascii=False)`
  encoded as UTF-8, over the `outputs` stored in the same audit card. To check
  it, recompute it from `audit["result"]["outputs"]`.
- **`verified: true`** means every function the tool declares (for
  `km_median`, `survival::survfit`) was traced and actually called while the
  tool's own code ran. Preconditions run outside that window. If a declared
  function isn't called, the run returns `implementation_mismatch` and no
  outputs. It does **not** mean the statistics were checked again; the golden
  tests do that.

For ok runs, `export_run` also returns two scripts with no StatRails code:
`prep.py` rebuilds `data.parquet` and `contract.json` from the source, and
`script.R` recomputes the result from them. Save both in one folder, then run
them from the repository (so pixi finds `pixi.toml`):

```sh
python prep.py [SOURCE]          # SOURCE: the data file, if not beside prep.py
pixi run Rscript script.R
```

R-only users can skip `prep.py`: `statrails data export <dataset> <folder>`
copies the worker's prepared data. `prep.py` refuses a source file that
differs from the run's; the R script stops if R or a package version differs
from the run, or if the data's hash differs from the run's. It writes out the factor levels
the run used, so the result doesn't depend on the locale. `run_tool` never
returns the script itself.

## Example questions

- "What's the median survival by sex in the lung dataset?" (`survival.km_median`),
  then "Give me the R script for that." (`export_run`)
- "Does survival differ by sex in lung, stratified by ECOG?" (`survival.logrank`;
  `ph.ecog` has one missing value, so the agent should ask you before dropping it)
- "What's the hazard ratio for women vs. men, adjusted for age?" (`survival.cox_hr_adjusted`)
- "What's the 1-year survival probability in lung?" (`survival.km_survival_at_t`)
- "In mgus2, what's the 10-year cumulative incidence of plasma cell malignancy by sex,
  accounting for death as a competing risk?" (`survival.cuminc_at_t`)
- "In birthwt, what's the risk difference in low birth weight between smokers and
  non-smokers?" (`categorical.risk_difference`; ask for the relative risk or odds
  ratio and you get `risk_ratio` / `odds_ratio`)
- "In birthwt, what's the adjusted odds ratio for smoking on low birth weight,
  controlling for age and race?" (`categorical.logistic_or_adjusted`)
- "In quine, do days absent differ by ethnicity, adjusted for sex, age and learner
  status?" (`categorical.negbin_rate_ratio_adjusted`; the Poisson tool flags the
  overdispersion and points here)
- "In wine, does warm temperature raise the bitterness rating, adjusting for skin
  contact?" (`categorical.proportional_odds_or_adjusted`)

## Tests

```sh
.venv/Scripts/python -m pytest                     # Python tests, the R golden harness, scripts and an end-to-end run
pixi run Rscript runtime/R/tests/run_golden.R      # golden tests only; --cards <dir> for another card set
```

## Not in v0.2

Real authentication, `register_data` (datasets come from the worker's
datasets file; see [data-registration.md](data-registration.md)), more than one worker per dataset, runtimes other than R, and
anything beyond localhost.
