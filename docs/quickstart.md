# Quickstart (v0.1, localhost)

v0.1 runs the server and one worker on your machine. The server talks MCP to
your AI client; the worker holds the data and runs the tools in R. The server
only ever sees column metadata and tool outputs.

```
Claude Code ──MCP (http://127.0.0.1:8000/mcp)──▶ statrails server
                                                    ▲ WebSocket (ws://127.0.0.1:8000/worker)
                                                    │ the worker dials out
                                              statrails worker ──▶ Rscript runtime/R/run_tool.R
                                                    └─ datasets.yaml → prepared parquet (data stays here)
```

## Requirements

- Python 3.11+
- R 4.5 with `survival`, `survRM2`, `jsonlite`, `yaml`, `arrow` and `digest`
  (`Rscript` on `PATH`, or set `STATRAILS_RSCRIPT`)

## Install

From the repository root:

```sh
python -m venv .venv
.venv/Scripts/python -m pip install -e ".[dev]"     # Windows
# .venv/bin/python -m pip install -e ".[dev]"       # macOS / Linux
```

This installs the `statrails` command into the virtual environment (activate it, or
call `.venv/Scripts/statrails`).

## 1. Start the server

```sh
export STATRAILS_TOKEN=choose-a-dev-token     # PowerShell: $env:STATRAILS_TOKEN = "choose-a-dev-token"
statrails server                               # MCP at http://127.0.0.1:8000/mcp
```

The server binds to 127.0.0.1 only. Without `STATRAILS_TOKEN` it uses the
development token `statrails-dev` and warns. Every MCP call is appended to
`~/.statrails/logs/events.jsonl` (`STATRAILS_HOME` moves `~/.statrails`).

## 2. Start a worker

In a second terminal, with the same token:

```sh
statrails worker connect --server ws://127.0.0.1:8000/worker --token $STATRAILS_TOKEN --name laptop
```

The worker prepares the datasets declared in
`src/statrails/worker/datasets.yaml` (`lung` and `mgus2` from the `survival`
package) into `~/.statrails/cache/`, then connects and announces their
metadata. It reconnects on its own if the server restarts.

Options: `--datasets <file>` for another dataset list, `--cards <dir>` (or
`STATRAILS_CARDS`) for another card directory, `--refresh` to re-prepare.

## 3. Connect Claude Code

```sh
claude mcp add --transport http statrails http://127.0.0.1:8000/mcp
```

The server's MCP instructions tell the agent the flow: `check_status` →
`search_tools` → `run_tool`.

## Example questions

- "What's the median survival by sex in the lung dataset?" (`survival.km_median`)
- "Does survival differ by sex in lung, stratified by ECOG?" (`survival.logrank`;
  `ph.ecog` has one missing value, so the agent should ask you before dropping it)
- "What's the hazard ratio for women vs. men, adjusted for age?" (`survival.cox_hr_adjusted`)
- "What's the 1-year survival probability in lung?" (`survival.km_survival_at_t`)
- "In mgus2, what's the 10-year cumulative incidence of plasma cell malignancy by sex,
  accounting for death as a competing risk?" (`survival.cuminc_at_t`)

## Tests

```sh
.venv/Scripts/python -m pytest                   # Python tests, the R golden harness and an end-to-end run
Rscript runtime/R/tests/run_golden.R             # golden tests only; --cards <dir> for another card set
```

## Not in v0.1

Real authentication, `register_data` (datasets come from the worker's
`datasets.yaml`), exportable scripts, pixi environments, more than one worker
per dataset, and anything beyond localhost.
