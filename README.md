# StatRails

**Validated statistical analyses for AI agents, run on your data, on your machine.**

> **Status: pre-alpha, v0.1 runs locally.** 11 survival tools (R) with golden
> tests, and a localhost MCP server + worker: see
> [docs/quickstart.md](docs/quickstart.md). The rest of this README describes
> where StatRails is headed.

## What it is

StatRails is an open-source [MCP](https://modelcontextprotocol.io) server that
lets any AI harness (Claude, Cursor, VS Code, and others) run **curated,
validated** statistical and ML analyses from R and Python packages.

- The AI searches a knowledge base of vetted tool configurations and picks one.
- A **worker** that you run, on your laptop, a company server, or an HPC
  login node, runs the analysis where the data lives.
- Every run is **logged and reproducible**, and a session can be exported as a
  plain R or Python script that runs without the AI.

Your data never leaves your environment. The hosted server coordinates; it
never sees the data.

## Why

The real alternative to StatRails isn't another MCP server. It's a general
coding agent writing R or Python from scratch every time. That works, but each
run is improvised. The same question can produce a different analysis, there's
no guarantee the method suits the data, and the trail is hard to audit.

StatRails puts the analysis on rails:

| | Code-writing agent | StatRails |
| --- | --- | --- |
| Method | Improvised each time | Validated tool configuration |
| Data checks | Ad hoc | Enforced data contract |
| Same question, same answer? | Not guaranteed | Yes, with a logged result |
| Audit trail | Chat history | Provenance record per call |
| Where the data goes | Wherever the agent runs | Stays on your worker |

It's built for people for whom "probably right" isn't good enough: biostatisticians,
regulated industries, and anyone who has to defend an analysis to a reviewer.

## How it will work

```
AI harness ──MCP──▶ StatRails server ◀──outbound connection── Worker (your machine)
                    • tool knowledge base                      • R + Python (pixi)
                    • search + gating                          • your data
                    • provenance log                           • runs the tool
```

1. You start a worker (`statrails connect --token …`). It dials out to the
   server, so you don't need to open ports.
2. The AI calls `search_tools`, then `run_tool`.
3. The server checks that a worker is connected and the data is registered and
   valid, then routes the job to that worker.
4. The worker validates the inputs, runs the tool locally, and returns only
   results.
5. The server logs the call and returns the results plus an interpretation
   guide to the AI.

The server exposes a few meta-tools (`check_status`, `register_data`,
`search_tools`, `run_tool`), not one MCP tool per function.

## Core ideas

- **A tool is a validated configuration, not a function.** One function (such
  as `survival::survfit`) can yield several tools. Each carries documentation,
  required data roles, preconditions, golden test cases, an interpretation
  guide, and the environment version it was validated against.
- **Data contracts.** Datasets are registered against a versioned schema with
  semantic roles (subject ID, time/event pair, group, covariate…) and rules.
  Tools declare what they need, and `run_tool` refuses with a specific error
  when the data doesn't meet it. Mismatches are fixed through logged
  transformations, never silent cleanup.
- **Three layers of validation.** *Numerical:* golden tests against reference
  output, run in CI. *Appropriateness:* precondition checks at run time.
  *Selection:* retrieval and end-to-end agent evals.
- **Provenance by default.** Each call records the tool version, parameters,
  input data hash, schema version, package versions, outputs, warnings, and the
  AI's interpretation next to the raw numbers.
- **Reproducible environments.** Workers use [pixi](https://pixi.sh) to pin R,
  Python, and system libraries with no root access and no container required.
  Container images can be built from the same lockfile when needed.

## Scope for v0

Start narrow and do one domain well: **survival analysis**, with roughly 20
carefully validated tool configurations. A small, trusted catalog beats a
thousand shallow ones.

First users: academic biostatisticians and small biotech or CRO statistics
teams.

## Open questions

- Build the worker connection on an existing relay, or write our own?
- Base the R side on [mcptools](https://cran.r-project.org/package=mcptools)?
- Schema format: plain YAML, or an existing standard (Frictionless Table
  Schema, LinkML)?
- Handling CRAN packages missing from conda-forge
- Worker auth and token model
- The first ~20 tool configurations
- License

## Contributing

The project is just starting. If you've been invited as an early collaborator,
the most useful things right now are opinions on the open questions above and
candidate survival-analysis tool configurations with reference outputs.

Once there's code, a good first contribution will be a single tool
configuration: its docs, golden tests, and interpretation guide.
