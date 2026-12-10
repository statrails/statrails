# StatRails

**Validated statistical analyses for AI agents, run on your data, on your machine.**

> **Beta (v0.2), invite-only.** StatRails works end to end: several
> [statistical toolkits](#toolkits), a hosted server at `api.statrails.com`, and a local mode. Expect rough edges and breaking changes,
> and **don't rely on results for decisions yet**: see
> [What beta means](#what-beta-means).

## What it is

StatRails is an open-source [MCP](https://modelcontextprotocol.io) server that
lets any AI harness (Claude, Cursor, VS Code, and others) run **curated,
validated** statistical analyses from R packages.

- The AI searches a catalog of vetted tool configurations and picks one.
- A **worker** that you run, on your laptop, a company server, or an HPC
  login node, runs the analysis where the data lives.
- Every run is **logged and reproducible**, and any run can be exported as a
  plain R script that runs without the AI.

Your data rows never leave the worker. The server does see column metadata
(names, labels, factor levels) and tool outputs, which is why sensitive data
belongs in [local mode](#2-choose-hosted-or-local).

## Get started

### 1. Get access

StatRails is invite-only during beta. You need:

- **access to this GitHub repository** (it is private), to install a worker;
- for the hosted server, **an invited Google account** and a **worker token**
  from the StatRails operator, sent over a private channel. Treat the token
  like a password.

### 2. Choose hosted or local

| | Hosted (`api.statrails.com`) | Local mode |
| --- | --- | --- |
| For | Public, synthetic or otherwise **non-sensitive** data | **Sensitive data** |
| Server runs | On StatRails infrastructure | On your machine |
| Server sees | Column metadata and tool outputs | Nothing leaves your machine |
| Sign-in | Google, from Claude Code | Local token |
| Guide | [docs/collaborators.md](docs/collaborators.md) | [docs/quickstart.md](docs/quickstart.md) |

**If your data is sensitive, use local mode.** Factor levels and outputs can
carry real data values, and the hosted server keeps logs during beta (see the
[data notice](docs/collaborators.md#data-notice)).

### 3. Connect (hosted)

Install StatRails and its R environment on the machine that will run the
worker, as in the *Requirements* and *Install* sections of
[docs/quickstart.md](docs/quickstart.md). Then:

```sh
# Add the server to Claude Code, then run /mcp → statrails → Authenticate (Google sign-in)
claude mcp add --transport http statrails https://api.statrails.com/mcp

# Start a worker; it dials out, so no ports need opening
statrails worker connect --server wss://api.statrails.com/worker \
  --token <your worker token> --name laptop
```

Google will show the app as unverified/testing; that's expected during beta.
Full details are in [docs/collaborators.md](docs/collaborators.md).

### 4. Test it

With no datasets file of your own, the worker serves demo datasets from R
packages (`lung` and `mgus2` from `survival`, `birthwt` from `MASS`, and
others). Start with those, before your own data:

1. Ask Claude: *"Check StatRails status."* It should list your worker and
   the demo datasets.
2. Ask: *"What's the median survival by sex in the lung dataset?"*
3. Ask: *"What's the hazard ratio for women vs. men, adjusted for age?"*
   Then try *"Make a Table 1 for birthwt by smoking status."*
4. Ask: *"Give me the scripts for the hazard ratio run."* (`export_run`). Save `prep.py`
   and `script.R` in one folder, then run `python prep.py` (rebuilds the
   data) and `pixi run Rscript script.R` from the repository. It should
   reproduce the numbers with no StatRails code; see
   [docs/quickstart.md](docs/quickstart.md#audit-cards-and-exported-scripts).

Then register your own data (`statrails data init` → `check` → `confirm`; see
[docs/data-registration.md](docs/data-registration.md)) and reconnect the worker.

### 5. Tell us what you find

Open an issue on this repository, or message the operator. Most useful:
wrong or surprising results, the agent picking the wrong tool or the wrong
columns, confusing errors, setup steps that failed, and analyses you
expected but couldn't find.

## What beta means

- **Results are not yet validated for decisions.** Every tool card is
  `draft`: the numbers are checked against reference outputs (golden tests),
  but no card has been signed off as validated. Check anything that matters.
- **Things will change.** Tool ids, arguments, the datasets file format and
  the worker protocol can change between versions, and an update may require
  updating your worker too.
- **No uptime guarantee.** The hosted server can restart or go down.
- **Full retention by default on the hosted server.** Calls, arguments and
  outputs are logged so we can fix problems. You can opt out with
  `set_data_retention("minimal")`; see the
  [data notice](docs/collaborators.md#data-notice).
- **Limits on the hosted server:** 3 workers, 50 datasets, 2 concurrent runs
  and 30 runs per minute per account.

## How it works

```
AI harness ──MCP──▶ StatRails server ◀──outbound WebSocket── Worker (your machine)
                    • tool catalog                            • R (pinned by pixi)
                    • search + gating                         • your data
                    • event log, audit cards                  • runs the tool
```

1. The worker prepares the datasets in its datasets file, then dials out to
   the server and announces their metadata (never rows).
2. The AI calls `check_status` and `describe_dataset` to see what's there
   (and `profile_dataset` to flag what a person should review, such as odd
   codings or placeholder values), `search_tools` to find candidate tools and the columns each can use, then
   `run_tool`.
3. The server checks the tool's data contract, then routes the job to the
   worker that holds the dataset.
4. The worker checks preconditions, runs the tool in an isolated R process,
   and returns only results.
5. The server writes an audit card and returns the results plus an
   interpretation guide. `export_run` returns the audit card and a
   standalone R script.

The hosted server signs users in with Google, and each collaborator sees and
runs only their own workers, datasets and runs.

## Core ideas

- **A tool is a validated configuration, not a function.** One function (such
  as `survival::survfit`) can yield several tools. Each carries documentation,
  required data roles, preconditions, golden test cases, an interpretation
  guide, and the environment version it was validated against.
- **Data contracts.** Datasets are registered with semantic roles (subject ID,
  time/event pair, visit…) and rules. Tools declare what they need, and
  `run_tool` refuses with a specific error when the data doesn't meet it.
  Mismatches are fixed through logged transformations, never silent cleanup.
- **Three layers of validation.** *Numerical:* golden tests against reference
  output, run in CI. *Appropriateness:* precondition checks at run time.
  *Selection:* retrieval and end-to-end agent evals.
- **Provenance by default.** Each run's audit card records the tool version,
  arguments, input data hash, package versions, outputs and warnings.
- **Reproducible environments.** Workers use [pixi](https://pixi.sh) to pin R
  and its packages with no root access and no container required.

## Toolkits

| Toolkit | Status | Coverage |
| --- | --- | --- |
| Survival | Built (11 tools) | [docs/survival-coverage.md](docs/survival-coverage.md) |
| Continuous / longitudinal | Built (8 tools) | [docs/continuous-coverage.md](docs/continuous-coverage.md) |
| Categorical | Built (17 tools) | [docs/categorical-coverage.md](docs/categorical-coverage.md) |
| Descriptive | Built (6 tools) | [docs/descriptive-coverage.md](docs/descriptive-coverage.md) |
| Missing data | Planned | |

First users: academic biostatisticians and small biotech or CRO statistics
teams.

## Documentation

| Doc | For |
| --- | --- |
| [collaborators.md](docs/collaborators.md) | Using the hosted server, and its data notice |
| [quickstart.md](docs/quickstart.md) | Install, local mode, audit cards, tests |
| [data-registration.md](docs/data-registration.md) | Registering your own datasets |
| [data-contract.md](docs/data-contract.md) | The prepared-data format workers produce |
| [tool-cards.md](docs/tool-cards.md) | How tools are defined: roles, checks, golden tests |

## Why

The real alternative to StatRails isn't another MCP server. It's a general
coding agent writing R or Python from scratch every time. That works, but each
run is improvised. The same question can produce a different analysis, there's
no guarantee the method suits the data, and the trail is hard to audit.

| | Code-writing agent | StatRails |
| --- | --- | --- |
| Method | Improvised each time | Validated tool configuration |
| Data checks | Ad hoc | Enforced data contract |
| Same question, same answer? | Not guaranteed | Yes, with a logged result |
| Audit trail | Chat history | Audit card per run |
| Where the data goes | Wherever the agent runs | Stays on your worker |

It's built for people for whom "probably right" isn't good enough:
biostatisticians, regulated industries, and anyone who has to defend an
analysis to a reviewer.

## Contributing

During beta the most useful contributions are test reports (see
[Tell us what you find](#5-tell-us-what-you-find)) and candidate tools: a
method you need, with reference outputs from a trusted source. Tool cards
are described in [docs/tool-cards.md](docs/tool-cards.md).

To run the tests:

```sh
.venv/Scripts/python -m pytest                    # Python tests, golden harness, end-to-end run
pixi run Rscript runtime/R/tests/run_golden.R     # golden tests only
```

## License

Apache License 2.0. See [LICENSE](LICENSE).
