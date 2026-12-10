# Using the hosted StatRails server

StatRails runs validated statistical tools for your AI assistant. The hosted server at
`https://api.statrails.com` lets you try it without running a server yourself: you sign in
with Google from Claude Code and connect a **worker** on your own machine, which holds your
data and runs the tools in R. Each collaborator sees and runs only their own workers,
datasets and runs.

## Who the hosted tier is for

**The hosted tier is for non-sensitive data only:** public datasets, synthetic data, or
anything you would be comfortable having an operator read. Even though rows never leave your
worker, the hosted server does see your **column names, labels, factor levels, and the tool
outputs** (estimates, counts, tables). Factor levels and outputs can carry real data values.

**If your data is sensitive, do not use `api.statrails.com`.** Use **local mode** instead:
the server and the worker both run on your own machine, so your data, metadata and results
never reach a StatRails server. See [quickstart.md](quickstart.md), which sets up exactly
that. (A one-command local setup is planned.)

Which AI provider you use with StatRails is your choice and follows your own organisation's
data policy. StatRails does not change what your AI client sends to its provider.

## 1. Get invited

Ask the StatRails operator to invite the Google account you will sign in with. You will
receive a **worker token** over a private channel. Treat it like a password: anyone holding
it can connect a worker as you. If it leaks, ask for it to be revoked.

## 2. Add StatRails to Claude Code

```sh
claude mcp add --transport http statrails https://api.statrails.com/mcp
```

Then, in Claude Code, run `/mcp`, choose **statrails** and **Authenticate**. A browser window
opens for Google sign-in. Sign in with the invited account. (While StatRails is in beta,
Google shows the app as unverified/testing; that is expected.)

## 3. Connect a worker with your data

Install StatRails and its R environment on the machine that holds your data, following the
*Requirements* and *Install* sections of [quickstart.md](quickstart.md). Then connect a worker:

```sh
statrails worker connect --server wss://api.statrails.com/worker \
  --token <your worker token> --name laptop
```

The worker dials out to the server; you don't need to open any port. Ask Claude to "check
StatRails status": it should list your worker and datasets.

Until you register data of your own, the worker serves demo datasets from R packages (`lung` and
`mgus2` from `survival`, `birthwt` from `MASS`, and others). Try a few questions on them first (see *Test it* in the
[README](../README.md#4-test-it)).

To add your own data, register it with `statrails data init <file>`, then review it with
`statrails data check` and record that you checked it with `statrails data confirm <id>`
(see [data-registration.md](data-registration.md)). This writes `~/.statrails/datasets.yaml`,
which the worker then serves in place of the demo datasets; restart the worker to pick it up.
`--datasets <file>` serves a different datasets file.

Limits per account: 3 connected workers, 50 datasets, 2 tool runs at a time, and 30 tool runs
per minute. Dataset ids must be unique across your own workers (other collaborators can use the
same ids without conflict).

## Data notice

StatRails is in **beta**. To find and fix problems, the hosted server keeps, by
default (**"full" retention**):

- **The event log**: one line per call you make (`check_status`, `describe_dataset`,
  `search_tools`, `run_tool`, `export_run`), with your email, the dataset id and hash, the
  search query and your question if given, the columns you bound, tool arguments, and for runs
  the outputs, warnings and timings.
- **Audit cards and scripts**: for every run, an audit card (tool, dataset hash, roles,
  arguments, outputs, R environment) and, for successful runs, the exported R script. These
  are what `export_run` returns.
- **Server logs** (journald): the server's Python logging, which records sign-ins (your email),
  worker connections (worker name and dataset ids) and errors.
- **Caddy access logs** (journald): the web server's request log: time, your IP address, the
  method and URL (such as `/mcp` or `/worker`, including any query string), request headers
  such as User-Agent (Caddy redacts `Authorization` and `Cookie`), status and size. Request
  and response bodies are not logged.

Your data rows are never sent to the server. Column metadata (names, labels, types, factor
levels, missing counts) is held in memory while your worker is connected.

**Who can read it:** only the StatRails operator, who runs the server. It is not shared with
other collaborators or anyone else.

**Opting out:** ask Claude to call `set_data_retention("minimal")`. From then on:

- the event log keeps only the time, your email, the tool name, the tool id, the status and
  reason, timings and the dataset hash for each call;
- audit cards and scripts are still written, so `export_run` works the same day, but they are
  deleted after 24 hours;
- **your earlier event-log lines and runs are deleted immediately.**

`check_status` shows your current retention setting. You can switch back with
`set_data_retention("full")`. Server and Caddy logs are kept by journald's normal rotation
under either setting.

**Deletion:** to have everything stored about you deleted (event-log lines and runs), ask the
operator; they run `statrails admin purge` for your account.
