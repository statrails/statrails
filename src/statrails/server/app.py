"""StatRails server: MCP tools (streamable HTTP at /mcp) + worker WebSocket (/worker).

One process, one ASGI app. The server holds metadata only; rows stay on the
worker.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import secrets
import time
from pathlib import Path
from typing import Any

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.routing import WebSocketRoute
from starlette.websockets import WebSocket, WebSocketDisconnect

from statrails import __version__
from statrails.paths import TOOLKITS_DIR, card_sha256s, load_cards
from statrails.roletypes import MULTI_COLUMN_ROLES, card_roles
from statrails.search import BM25, BM25Search, filter_reasons, signature_from_metadata, tokenize
from statrails.server.accounts import RETENTIONS, Accounts
from statrails.server.eventlog import EventLog
from statrails.server.oauth import CALLBACK_PATH, GoogleProxyProvider, PublicConfig
from statrails.server.registry import JOB_TIMEOUT, LOCAL_OWNER, PUBLIC_LIMITS, HelloRefused, Limits, Registry, WorkerConn
from statrails.server.runs import RunStore, build_audit_card, purge_user
from statrails.server.validation import ValidationError, eligible_columns, validate_run

log = logging.getLogger("statrails.server")

SEARCH_FIELDS = ["title", "aliases", "description"]
DEFAULT_TOKEN = "statrails-dev"
WORKER_PROTOCOL = 2  # oldest worker protocol this server accepts
WS_MAX_SIZE = 16 * 1024 * 1024  # worker WebSocket messages are capped at 16 MiB (uvicorn ws_max_size)
SWEEP_INTERVAL = 3600.0  # public mode: retention sweep at startup and hourly

WORKER_HINT = (
    "Start a worker in another terminal: "
    "`statrails worker connect --server ws://127.0.0.1:8000/worker --token <STATRAILS_TOKEN> --name laptop`."
)
PUBLIC_WORKER_HINT = (
    "Start a worker on the machine with your data: "
    "`statrails worker connect --server wss://{host}/worker --token <your worker token> --name laptop`."
)


class ConfigError(Exception):
    """Invalid server configuration; the server refuses to start."""


def auth_mode() -> str:
    """"local" (STATRAILS_AUTH unset) or "google" (public mode)."""
    mode = (os.environ.get("STATRAILS_AUTH") or "").strip().lower()
    if mode in ("", "local"):
        return "local"
    if mode == "google":
        return "google"
    raise ConfigError(f"STATRAILS_AUTH must be unset or 'google', not {mode!r}.")


def public_config_from_env() -> PublicConfig:
    """Public mode settings; ConfigError names every missing variable."""
    names = ("STATRAILS_PUBLIC_URL", "GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET")
    missing = [n for n in names if not os.environ.get(n)]
    if missing:
        raise ConfigError(f"STATRAILS_AUTH=google needs {', '.join(missing)}.")
    extra = {"data_notice_url": os.environ["STATRAILS_DATA_NOTICE_URL"]} if os.environ.get("STATRAILS_DATA_NOTICE_URL") else {}
    return PublicConfig(os.environ["STATRAILS_PUBLIC_URL"], os.environ["GOOGLE_CLIENT_ID"],
                        os.environ["GOOGLE_CLIENT_SECRET"], **extra)

INSTRUCTIONS = """\
StatRails runs validated statistical tools on datasets that stay on the user's machine.
You never see rows; you see column metadata and tool outputs.

Flow:
1. check_status: the catalog of available datasets (description, rows, number of
   columns, and the columns marked time/event/event_type). It lists no other columns.
2. search_tools(query, dataset_id): find candidate tools for the question. Read
   when_to_use / when_not_to_use, the estimand and the required data roles; each
   result's eligible_columns lists the columns each role can bind. Tools that can't
   run on the dataset are listed under filtered_out with a reason.
   When you can tell which column(s) the question measures (its endpoint: the outcome,
   or the time and event columns of a survival question), pass them as
   endpoint_columns, e.g. search_tools(query, dataset_id, endpoint_columns=["AGE"]).
   Tools that can't take them as their outcome are filtered out. Omit it when unsure.
   To find a column the user names in their own words, call
   describe_dataset(dataset_id, query="...") (searches column names and labels), or
   describe_dataset(dataset_id, columns=[...]) for exact names. It gives each
   column's label, type, levels and missing count.
3. run_tool(tool_id, dataset_id, roles, args): bind roles to column names, e.g.
   {"time": "time", "event": "event", "group": "sex"}. Column roles (time, event,
   event_type, subject_id, visit) must use the columns the dataset marks with that
   role. Bind each column to one role only.

4. export_run(run_id): when the user asks how a result was computed or wants to
   rerun it, pass the run_id from run_tool. It returns the run's audit card (tool and
   card version, dataset hash, package functions called, environment) and, for ok
   runs, two scripts: prep.py rebuilds the prepared data from the source, and a
   standalone R script recomputes the result from that data.

Results:
- status "ok": report the outputs following interpretation.guide and pitfalls;
  consider follow_ups.
- status "needs_decision": the bound columns have missing values, or (paired tools,
  reason incomplete_pairs) some subjects lack a row at one of the paired visits. Tell
  the user the counts (n_missing, n_missing_by_group, or incomplete_pairs) and ask
  whether to drop those rows or subjects; only then re-call with
  na_action="complete_case". When allowed_na_actions includes "available_case"
  (descriptive summaries), the user may instead keep each variable's available
  values: every summary then reports its own n and n_missing, and only rows with
  missing values in other roles (e.g. the group) are dropped. When it includes
  "multiple_imputation" (analysis tools whose outcome or covariates may be imputed),
  the user may instead have the missing outcome/covariate values imputed under
  missing at random: na_action="multiple_imputation" (optional na_options {m, seed,
  auxiliary}) runs the tool on m imputed datasets and pools the results with Rubin's
  rules; report the `mi` block (m, seed, n_imputed) and say the result assumes MAR.
  Never choose for the user silently.
- status "refused": a precondition failed or the data can't support the tool;
  explain the message and suggest the alternative it names.
- status "error": fix the call (the message says what is wrong) or call check_status.
  Reason repeated_measures means the dataset has several rows per subject (it marks a
  visit column) and the tool assumes one; use a tool from `alternatives`.
Always report n_used / n_dropped alongside results.
If a result has dataset_status "draft", say so when reporting it: the dataset's
registration (roles, labels, levels) was not confirmed by a person.
To help finish a draft, call profile_dataset(dataset_id): it lists what to review,
with suggested edits. Propose them; nothing is applied by you or the tool. The person
edits their datasets file, runs `statrails data check` / `confirm` and restarts the worker.
"""


def _card_summary(card: dict, score: float | None = None) -> dict:
    out = {
        "id": card["id"],
        "version": card["version"],
        "title": card["title"],
        "description": " ".join(str(card.get("description", "")).split()),
        "estimand": " ".join(str((card.get("estimand") or {}).get("summary", "")).split()),
        "data_roles": card["data_roles"],
        "arguments": [
            {k: a.get(k) for k in ("name", "type", "default", "allowed", "required", "doc") if a.get(k) is not None}
            for a in card.get("arguments") or []
        ],
        "when_to_use": card.get("when_to_use") or [],
        "when_not_to_use": card.get("when_not_to_use") or [],
    }
    if score is not None:
        out["score"] = round(score, 4)
    return out


def _dataset_summary(worker: str, meta: dict) -> dict:
    """check_status catalog entry: no column list (describe_dataset has those)."""
    return {
        "id": meta["id"],
        "worker": worker,
        "description": meta.get("description", ""),
        "n_rows": meta.get("n_rows"),
        "n_columns": len(meta["columns"]),
        "hash": meta.get("hash"),
        "status": meta.get("status"),
        **({"status_note": meta["status_note"]} if meta.get("status_note") else {}),
        "role_columns": {c["role"]: c["name"] for c in meta["columns"] if c.get("role")},
    }


ENDPOINT_MAX = 3  # search_tools endpoint_columns: at most this many columns

# Added to run_tool warnings (and describe_dataset) for a draft dataset.
DRAFT_WARNING = ("Dataset registration not confirmed by a person (status draft); roles, labels and levels "
                 "may be guesses.")


def _endpoint_problem(endpoint_columns, meta: dict) -> str | None:
    """Why search_tools' endpoint_columns is invalid for this dataset, or None (also when absent)."""
    if endpoint_columns is None:
        return None
    if not isinstance(endpoint_columns, list) or not all(isinstance(c, str) for c in endpoint_columns):
        return ("endpoint_columns must be a list of column names, e.g. [\"AGE\"] or [\"time\", \"status\"]; "
                f"got {endpoint_columns!r}.")
    if len(endpoint_columns) > ENDPOINT_MAX:
        return (f"endpoint_columns names {len(endpoint_columns)} columns; give at most {ENDPOINT_MAX} "
                "(the column(s) the question measures).")
    dupes = sorted({c for c in endpoint_columns if endpoint_columns.count(c) > 1})
    if dupes:
        return f"endpoint_columns names {', '.join(dupes)} more than once; give each column once."
    names = {c["name"] for c in meta["columns"]}
    unknown = [c for c in endpoint_columns if c not in names]
    if unknown:
        return (f"endpoint_columns names column(s) not in dataset '{meta['id']}': {', '.join(unknown)}. "
                f"Use describe_dataset('{meta['id']}', query=...) to find the column names.")
    return None


COLUMN_FIELDS = ("name", "label", "type", "role", "n_levels", "levels", "levels_truncated", "levels_source", "n_missing",
                 "integer_valued")
DESCRIBE_ALL_MAX = 50  # describe_dataset lists every column up to this many


def _column_summary(col: dict) -> dict:
    return {k: col.get(k) for k in COLUMN_FIELDS if col.get(k) is not None}


def _revoked(conn: WorkerConn) -> dict:
    return {"status": "error", "reason": "worker_revoked",
            "message": f"Worker '{conn.name}' is no longer authorized (its token was revoked or the "
            "account disabled), so it was disconnected. Connect a worker with a valid token."}


class StatRailsServer:
    def __init__(
        self,
        token: str,
        cards_dir: Path = TOOLKITS_DIR,
        log_path: Path | None = None,
        trace_path: Path | None = None,
        job_timeout: float = JOB_TIMEOUT,
        runs_dir: Path | None = None,
        public: PublicConfig | None = None,
        accounts: Accounts | None = None,
        google_transport=None,
        limits: Limits | None = None,
    ):
        """Local mode when `public` is None (shared worker `token`, every
        caller is owner "local"). Public mode with a PublicConfig: Google
        OAuth on /mcp, per-user worker tokens from `accounts`, per-owner
        isolation and limits. `google_transport` is an httpx transport for
        tests (a fake Google)."""
        if public is not None and trace_path is not None:
            raise ConfigError("WebSocket tracing (STATRAILS_WS_TRACE) is not allowed in public mode.")
        self.token = token
        self.public = public
        self.cards = load_cards(cards_dir)
        self.card_sha256 = card_sha256s(cards_dir)
        self.runs = RunStore(runs_dir)
        self.search_index = BM25Search(self.cards, SEARCH_FIELDS)
        self.registry = Registry(trace_path=trace_path, limits=limits or (PUBLIC_LIMITS if public else Limits()))
        self.events = EventLog(log_path)
        self.job_timeout = job_timeout
        self.sweep_interval = SWEEP_INTERVAL
        self.sweep_runs = 0  # retention sweeps done (public mode)
        if public is None:
            self.accounts = None
            self.oauth = None
            self.worker_hint = WORKER_HINT
            self.mcp = MCPServer(name="statrails", instructions=INSTRUCTIONS, version=__version__)
        else:
            self.accounts = accounts or Accounts()
            self.oauth = GoogleProxyProvider(self.accounts, public, transport=google_transport)
            self.worker_hint = PUBLIC_WORKER_HINT.format(host=public.host)
            auth = AuthSettings(
                issuer_url=public.public_url,
                resource_server_url=public.resource_url,
                client_registration_options=ClientRegistrationOptions(enabled=True),
                revocation_options=RevocationOptions(enabled=True),
                validate_token_resource=True,
            )
            self.mcp = MCPServer(name="statrails", instructions=INSTRUCTIONS, version=__version__,
                                 auth=auth, auth_server_provider=self.oauth)
            self.mcp.custom_route(CALLBACK_PATH, methods=["GET"])(self.oauth.google_callback)
        self._register_tools()

    # -------------------------------------------------------- caller / log

    def _caller(self) -> str:
        """The owner of the current MCP call: the signed-in email in public mode, "local" otherwise."""
        if self.public is None:
            return LOCAL_OWNER
        token = get_access_token()
        if token is None or not token.subject:
            raise PermissionError("No signed-in user on this request.")
        return token.subject

    def _retention(self, owner: str) -> str:
        return self.accounts.retention(owner) if self.accounts is not None else "full"

    def _log(self, event: dict, owner: str) -> dict:
        return self.events.append(event, owner, self._retention(owner))

    # ------------------------------------------------------------- MCP tools

    def _register_tools(self) -> None:
        mcp = self.mcp

        @mcp.tool()
        async def check_status() -> dict:
            """Show connected workers and the catalog of datasets they serve (description, rows,
            number of columns, hash, and the role-marked columns). Call this first; use
            describe_dataset for a dataset's columns."""
            return self.check_status(self._caller())

        @mcp.tool()
        async def describe_dataset(dataset_id: str, query: str | None = None, columns: list[str] | None = None,
                                   k: int = 20) -> dict:
            """Describe a dataset's columns: name, label, type, column role, levels, missing
            counts. With no filter it lists every column of a dataset with up to 50 columns
            (only the role columns for larger ones). `query` searches column names and labels
            (e.g. "hemoglobin", "time to progression") and returns the best k; `columns` looks
            up exact column names."""
            return self.describe_dataset(dataset_id, query, columns, k, owner=self._caller())

        @mcp.tool()
        async def profile_dataset(dataset_id: str, columns: list[str] | None = None) -> dict:
            """What a person should still review in a dataset, computed on their machine: column
            summaries (missing and distinct counts, category counts with small ones hidden,
            5-number summaries; no values of identifiers or free text), findings such as an
            inverted censoring flag, repeated subjects, -99 placeholders or text dates, each with
            a suggested edit of the datasets file, and checks of derived columns. Read-only: it
            changes nothing. `columns` (exact names) limits it to those columns."""
            return await self.profile_dataset(dataset_id, columns, owner=self._caller())

        @mcp.tool()
        async def search_tools(query: str, dataset_id: str, k: int = 5, user_question: str | None = None,
                               endpoint_columns: list[str] | None = None) -> dict:
            """Search the validated tools for an analysis question on a dataset. Returns the top-k
            tool cards that can run on the dataset (with estimand, data roles, the columns each
            role can bind, arguments, when to use and when not to use) and the tools filtered out
            because the dataset can't supply
            their data roles. `query` is a short analysis description; pass the user's own words
            as `user_question` when they differ. `endpoint_columns` (optional, 1-3 column names):
            the column(s) the question measures, e.g. ["AGE"] for "compare age by sex", or the time
            and event columns for a survival question. Tools that can't take them as their outcome
            are filtered out. Pass them when you can identify them; omit them when unsure."""
            return self.search_tools(query, dataset_id, k, user_question, endpoint_columns, owner=self._caller())

        @mcp.tool()
        async def run_tool(
            tool_id: str,
            dataset_id: str,
            roles: dict[str, str | list[str]],
            args: dict[str, Any] | None = None,
            na_action: str = "refuse",
            na_options: dict[str, Any] | None = None,
        ) -> dict:
            """Run a tool on a dataset. `roles` binds the tool's data roles to column names, e.g.
            {"time": "time", "event": "event", "group": "sex"}; covariate, strata and variable take a list.
            `args` are the tool's arguments (see search_tools). `na_action` is "refuse" (default),
            "complete_case" or "available_case"; only use "complete_case" after the user agreed to drop
            rows with missing values, or "available_case" (tools whose na_policy lists it, e.g.
            descriptive summaries) after the user agreed to keep each variable's available values,
            or "multiple_imputation" (tools whose needs_decision lists it) after the user agreed to
            impute missing outcome/covariate values under missing at random. `na_options` (only with
            multiple_imputation): {"m": imputations (default 20), "seed": (default 20261210),
            "auxiliary": [extra columns used only to predict the missing values]}."""
            return await self.run_tool(tool_id, dataset_id, roles, args, na_action, owner=self._caller(),
                                       na_options=na_options)

        @mcp.tool()
        async def export_run(run_id: str, include_script: bool = True) -> dict:
            """Get the audit card of an earlier run_tool call and, for ok runs, prep.py (rebuilds
            the prepared data from the source) and a standalone R script that recomputes the result
            from that data (no StatRails needed). Use it
            when the user asks how a result was computed or wants to rerun it. `run_id` is the
            run_id returned by run_tool."""
            return self.export_run(run_id, include_script, owner=self._caller())

        if self.public is not None:
            @mcp.tool()
            async def set_data_retention(mode: str) -> dict:
                """Choose what the StatRails server keeps about your use. "full" (default while
                StatRails is in development): the event log of your calls, and audit cards and
                scripts of your runs. "minimal": only tool ids, statuses and timings in the event
                log, and audit cards deleted after 24 h. Switching to "minimal" also deletes your
                earlier event-log lines and runs. Only call this when the user asks."""
                return self.set_data_retention(mode, owner=self._caller())

    def set_data_retention(self, mode: str, owner: str) -> dict:
        if self.accounts is None:
            return {"status": "error", "reason": "not_public",
                    "message": "Data retention settings exist only on the hosted server."}
        if mode not in RETENTIONS:
            self._log({"mcp_tool": "set_data_retention", "status": "error", "reason": "bad_mode"}, owner)
            return {"status": "error", "reason": "bad_mode", "message": f"mode must be one of {list(RETENTIONS)}."}
        self.accounts.set_retention(owner, mode)
        out = {"status": "ok", "retention": mode}
        if mode == "minimal":
            # Same routine as `statrails admin purge`; the change event is written after it.
            out["purged"] = purge_user(owner, self.events, self.runs)
        self._log({"mcp_tool": "set_data_retention", "status": "ok", "reason": f"set_{mode}"}, owner)
        return out

    def export_run(self, run_id: str, include_script: bool = True, owner: str = LOCAL_OWNER) -> dict:
        event = {"mcp_tool": "export_run", "run_id": run_id, "include_script": include_script}
        run = self.runs.load(run_id, owner)
        if run is None:
            self._log({**event, "status": "error", "reason": "unknown_run"}, owner)
            return {"status": "error", "reason": "unknown_run",
                    "message": f"No run '{run_id}'. Use the run_id returned by run_tool."}
        out = {"status": "ok", "run_id": run_id, "audit": run["audit"]}
        if self.public is None:
            out["paths"] = run["paths"]  # server-absolute paths only make sense locally
        if include_script:
            out["script"] = run["script"]
            out["prep_script"] = run.get("prep_script")
            if run["script"] is None:
                out["script_note"] = "Only runs with status ok have an exported script."
            else:
                out["script_usage"] = (
                    "Two parts. Save prep_script as prep.py and script as script.R in one directory. "
                    "`python prep.py [SOURCE]` rebuilds data.parquet and contract.json from the source "
                    "(needs polars); without Python, copy them from the worker with "
                    "`statrails data export <dataset> <dir>`. Then `pixi run Rscript script.R` from that "
                    "directory recomputes the result; it needs only the pinned R packages.")
        self._log({**event, "status": "ok", "has_script": run["script"] is not None}, owner)
        return out

    def check_status(self, owner: str = LOCAL_OWNER) -> dict:
        workers = [
            {"name": w.name, "connected_at": w.connected_at, "datasets": sorted(w.datasets)}
            for w in self.registry.workers_of(owner)
        ]
        datasets = [_dataset_summary(worker, meta) for worker, meta in self.registry.all_datasets(owner)]
        if not workers:
            next_steps = f"No worker is connected, so no datasets are available. {self.worker_hint}"
        else:
            next_steps = ("Call search_tools(query, dataset_id) with the analysis question, then run_tool. "
                          "Use describe_dataset(dataset_id, query=...) to find columns.")
        self._log({"mcp_tool": "check_status", "status": "ok", "n_workers": len(workers),
                   "datasets": [d["id"] for d in datasets]}, owner)
        out = {"workers": workers, "datasets": datasets, "n_tools": len(self.cards), "next_steps": next_steps}
        if self.public is not None:
            out["account"] = {"email": owner, "retention": self._retention(owner),
                              "data_notice_url": self.public.data_notice_url}
        return out

    def describe_dataset(self, dataset_id: str, query: str | None = None, columns: list[str] | None = None,
                         k: int = 20, owner: str = LOCAL_OWNER) -> dict:
        event = {"mcp_tool": "describe_dataset", "dataset_id": dataset_id, "query": query, "columns": columns, "k": k}
        found = self._dataset_or_error(dataset_id, owner)
        if isinstance(found, dict):
            self._log({**event, "status": "error", "reason": found["reason"]}, owner)
            return found
        _, meta = found
        cols = meta["columns"]
        by_name = {c["name"]: c for c in cols}
        out = {"status": "ok", "dataset_id": dataset_id, "n_columns": len(cols)}
        if meta.get("status"):
            out["dataset_status"] = meta["status"]
            if meta["status"] == "draft":
                out["dataset_status_note"] = DRAFT_WARNING
        if columns:
            out["columns"] = [_column_summary(by_name[n]) for n in columns if n in by_name]
            out["unknown"] = [n for n in columns if n not in by_name]
        elif query:
            docs = {c["name"]: tokenize(f"{c['name']} {c.get('label') or ''}") for c in cols}
            bm25, q = BM25(docs), tokenize(query)
            scored = sorted(((bm25.score(q, n), i, n) for i, n in enumerate(docs)), key=lambda x: (-x[0], x[1]))
            hits = [(s, n) for s, _, n in scored if s > 0][: max(1, int(k))]
            out["columns"] = [{**_column_summary(by_name[n]), "score": round(s, 4)} for s, n in hits]
            if not hits:
                out["message"] = f"No column name or label matches '{query}'. Try other words, or `columns` with exact names."
        elif len(cols) <= DESCRIBE_ALL_MAX:
            out["columns"] = [_column_summary(c) for c in cols]
        else:
            out["columns"] = [_column_summary(c) for c in cols if c.get("role")]
            out["message"] = (
                f"{dataset_id} has {len(cols)} columns; only the role columns are listed. Pass `query` "
                "(words from a column name or label) or `columns` (exact names) to see others."
            )
        self._log({**event, "status": "ok", "returned": [c["name"] for c in out["columns"]]}, owner)
        return out

    async def profile_dataset(self, dataset_id: str, columns: list[str] | None = None,
                              owner: str = LOCAL_OWNER) -> dict:
        response: dict[str, Any] = {"status": "error", "reason": "internal_error", "message": "Unexpected server error."}
        refused = self.registry.start_run(owner)
        try:
            if refused:
                response = {"status": "error", "reason": "rate_limited", "message": refused}
            else:
                response = await self._profile_dataset(dataset_id, columns, owner)
        except Exception as e:
            log.exception("profile_dataset failed")
            response = {"status": "error", "reason": "internal_error", "message": f"{type(e).__name__}: {e}"}
        finally:
            if not refused:
                self.registry.finish_run(owner)
            # Never the profile itself: only that it was asked for and how it went.
            event = {"mcp_tool": "profile_dataset", "dataset_id": dataset_id, "status": response.get("status")}
            if response.get("reason"):
                event["reason"] = response["reason"]
            if "findings" in response:
                event["n_findings"] = len(response["findings"])
            self._log(event, owner)
        return response

    async def _profile_dataset(self, dataset_id: str, columns: list[str] | None, owner: str) -> dict:
        found = self._dataset_or_error(dataset_id, owner)
        if isinstance(found, dict):
            return found
        conn, _ = found
        if "profile" not in conn.features:
            return {"status": "error", "reason": "worker_outdated",
                    "message": f"Worker '{conn.name}' is too old to profile datasets. Update StatRails on that "
                    "machine and restart the worker."}
        if not await self._worker_still_authorized(conn):
            return _revoked(conn)
        job = {"type": "profile", "dataset_id": dataset_id}
        if columns:
            job["columns"] = list(columns)
        try:
            result, _ = await self.registry.dispatch(conn, job, self.job_timeout)
        except asyncio.TimeoutError:
            return {"status": "error", "reason": "timeout",
                    "message": f"The worker did not answer within {self.job_timeout:.0f} s."}
        except ConnectionError as e:
            return {"status": "error", "reason": "worker_disconnected", "message": str(e)}
        return result.get("response") or {"status": "error", "reason": "internal_error",
                                          "message": "The worker sent an empty answer."}

    def _dataset_or_error(self, dataset_id: str, owner: str = LOCAL_OWNER) -> tuple[WorkerConn, dict] | dict:
        """The caller's dataset, or the error to return. Another owner's
        dataset gets exactly the same error as one that does not exist."""
        found = self.registry.dataset(dataset_id, owner)
        if found is not None:
            return found
        if not self.registry.workers_of(owner):
            return {
                "status": "error",
                "reason": "no_worker",
                "message": f"No worker is connected, so dataset '{dataset_id}' is not available. "
                f"Call check_status to see connected workers and datasets. {self.worker_hint}",
            }
        available = self.registry.dataset_ids(owner)
        return {
            "status": "error",
            "reason": "unknown_dataset",
            "message": f"Dataset '{dataset_id}' is not served by any connected worker. "
            f"Available: {', '.join(available) or 'none'}. Call check_status for details.",
        }

    @staticmethod
    def _search_result(card: dict, score: float, meta: dict) -> dict:
        out = _card_summary(card, score)
        out["eligible_columns"], counts = eligible_columns(card, meta)
        out["n_eligible"] = counts
        return out

    def search_tools(self, query: str, dataset_id: str, k: int = 5, user_question: str | None = None,
                     endpoint_columns: list[str] | None = None, owner: str = LOCAL_OWNER) -> dict:
        event = {"mcp_tool": "search_tools", "query": query, "dataset_id": dataset_id, "k": k,
                 "user_question": user_question}
        if endpoint_columns is not None:
            event["endpoint_columns"] = endpoint_columns
        found = self._dataset_or_error(dataset_id, owner)
        if isinstance(found, dict):
            self._log({**event, "status": "error", "reason": found["reason"]}, owner)
            return found
        _, meta = found
        problem = _endpoint_problem(endpoint_columns, meta)
        if problem:
            self._log({**event, "status": "error", "reason": "invalid_arguments"}, owner)
            return {"status": "error", "reason": "invalid_arguments", "message": problem}
        endpoint = list(endpoint_columns) if endpoint_columns else None
        signature = signature_from_metadata(meta)
        ranked = self.search_index.search(query, signature, endpoint)[: max(1, int(k))]
        reasons = filter_reasons(self.cards, signature, endpoint)
        result = {
            "status": "ok",
            "dataset_id": dataset_id,
            "query": query,
            "results": [self._search_result(self.cards[t], s, meta) for t, s in ranked],
            "filtered_out": [{"id": t, "title": self.cards[t]["title"], "reason": r} for t, r in sorted(reasons.items())],
            "next_steps": "Pick the tool whose estimand matches the question, then call run_tool with roles bound to column names.",
        }
        if endpoint:
            result["endpoint_columns"] = endpoint
            if not ranked:
                result["next_steps"] = (
                    f"No tool can take {', '.join(endpoint)} as its endpoint on this dataset. Check the endpoint "
                    "column(s) with describe_dataset, or search again without endpoint_columns."
                )
        self._log({**event, "status": "ok", "results": [r["id"] for r in result["results"]],
                   "scores": [r["score"] for r in result["results"]],
                   "filtered_out": [f["id"] for f in result["filtered_out"]]}, owner)
        return result

    async def run_tool(self, tool_id: str, dataset_id: str, roles: dict | None, args: dict | None, na_action: str | None,
                       owner: str = LOCAL_OWNER, na_options: dict | None = None) -> dict:
        started = time.perf_counter()
        event: dict[str, Any] = {
            "event_id": self.events.new_id(),
            "mcp_tool": "run_tool",
            "tool_id": tool_id,
            "dataset_id": dataset_id,
            "roles": roles,
            "args": args,
            "na_action": na_action,
            **({"na_options": na_options} if na_options is not None else {}),
            "dispatched": False,
        }
        response: dict[str, Any] = {"status": "error", "reason": "internal_error", "message": "Unexpected server error."}
        refused = self.registry.start_run(owner)
        try:
            if refused:
                response = {"status": "error", "reason": "rate_limited", "message": refused}
            else:
                response = await self._run_tool(event, tool_id, dataset_id, roles, args, na_action, owner, na_options)
        except Exception as e:  # logged below; the event is still written
            log.exception("run_tool failed")
            response = {"status": "error", "reason": "internal_error", "message": f"{type(e).__name__}: {e}"}
        finally:
            if not refused:
                self.registry.finish_run(owner)
            event["status"] = response.get("status")
            if response.get("reason"):
                event["reason"] = response["reason"]
            if response.get("message"):
                event["message"] = response["message"]
            event.setdefault("timings", {})["server_seconds"] = round(time.perf_counter() - started, 3)
            self._log(event, owner)
        if event["dispatched"]:
            response["run_id"] = event["event_id"]  # export_run(run_id) returns its audit card
        response["provenance_id"] = event["event_id"]  # deprecated alias of run_id
        return response

    def _visit_tools(self, card: dict) -> list[str]:
        """Tools to suggest when the repeated_measures guard refuses `card`: the
        tools that take the visit role, from the card's own toolkit if it has any."""
        visit = [t for t, c in self.cards.items() if "visit" in card_roles(c)]
        same = [t for t in visit if t.split(".")[0] == card["id"].split(".")[0]]
        return sorted(same or visit)

    async def _run_tool(self, event: dict, tool_id: str, dataset_id: str, roles, args, na_action, owner: str,
                        na_options: dict | None = None) -> dict:
        card = self.cards.get(tool_id)
        if card is None:
            return {"status": "error", "reason": "unknown_tool",
                    "message": f"No tool '{tool_id}'. Use search_tools to find tool ids."}
        found = self._dataset_or_error(dataset_id, owner)
        if isinstance(found, dict):
            return found
        conn, meta = found
        try:
            roles_n = validate_run(card, meta, roles, args, na_action, alternatives=self._visit_tools(card),
                                   na_options=na_options)
        except ValidationError as e:
            return {"status": "error", "reason": e.reason, "message": " ".join(e.messages), "errors": e.messages,
                    **e.extra}

        job = {
            "type": "job",
            "tool_id": tool_id,
            "card_version": card["version"],
            "dataset_id": dataset_id,
            "roles": {r: (c if r in MULTI_COLUMN_ROLES else c[0]) for r, c in roles_n.items()},
            "args": args or {},
            "na_action": na_action or "refuse",
            "run_id": event["event_id"],
        }
        if na_options is not None:
            job["na_options"] = na_options
        # A card with a long-running method sets timeout_s (TK5): the job may run that
        # long on the worker, and the server waits a little longer for the answer.
        card_timeout = float(card.get("timeout_s") or 0)
        if card_timeout:
            job["timeout_s"] = card_timeout
        timeout = max(self.job_timeout, card_timeout + 20) if card_timeout else self.job_timeout
        if not await self._worker_still_authorized(conn):
            return _revoked(conn)
        event.update({"dispatched": True, "worker": conn.name, "card_version": card["version"],
                      "dataset_hash": meta.get("hash")})
        started = time.perf_counter()
        try:
            result, _ = await self.registry.dispatch(conn, job, timeout)
        except asyncio.TimeoutError:
            result = {"response": {"status": "error", "reason": "timeout",
                                   "message": f"The worker did not answer within {timeout:.0f} s."}}
        except ConnectionError as e:
            result = {"response": {"status": "error", "reason": "worker_disconnected", "message": str(e)}}
        seconds = time.perf_counter() - started

        r = result.get("response") or {}
        event["timings"] = {"roundtrip_seconds": round(seconds, 3), **(result.get("timing") or {}),
                            **(r.get("timing") or {})}
        # Every dispatched run gets an audit card; ok runs also get the script.
        # The script is stored, not returned: export_run hands it out.
        audit = build_audit_card(
            run_id=event["event_id"], card=card, card_sha256=self.card_sha256.get(tool_id), dataset_meta=meta,
            job=job, worker=conn.name, runtime=conn.runtimes.get(card.get("runtime", "r")) or {},
            response=r, timings=event["timings"], owner=owner, retention=self._retention(owner),
        )
        script = r.get("script") if r.get("status") == "ok" else None
        prep_script = r.get("prep_script") if script is not None else None
        event["run_files"] = self.runs.write(audit, script, prep_script)
        event.update({k: r.get(k) for k in ("versions", "outputs", "warnings", "n_used", "n_dropped", "checks")})

        response = {k: r.get(k) for k in ("status", "reason", "message") if r.get(k) is not None}
        response.update({
            "tool_id": tool_id,
            "card_version": card["version"],
            "dataset_id": dataset_id,
            "dataset_hash": meta.get("hash"),
            "dataset_status": meta.get("status"),
            "roles": job["roles"],
            "args": job["args"],
            "na_action": job["na_action"],
            **({"na_options": job["na_options"]} if "na_options" in job else {}),
            "outputs": r.get("outputs") or [],
            "warnings": (r.get("warnings") or [])
            + ([f"Dataset '{dataset_id}': {DRAFT_WARNING}"] if meta.get("status") == "draft" else []),
            "checks": r.get("checks") or [],
            "n_used": r.get("n_used"),
            "n_dropped": r.get("n_dropped"),
        })
        for key in ("n_missing", "n_missing_by_group", "group_column", "allowed_na_actions", "check", "implementation",
                    "incomplete_pairs", "redirect", "subtool", "mi", "logged_events", "n_rows_added"):
            if r.get(key) is not None:
                response[key] = r[key]
        if r.get("status") == "ok":
            interp = card.get("interpretation") or {}
            response["interpretation_guide"] = " ".join(str(interp.get("guide", "")).split())
            response["pitfalls"] = interp.get("pitfalls") or []
            response["follow_ups"] = card.get("follow_ups") or []
        return response

    # ------------------------------------------------------------ WebSocket

    async def worker_endpoint(self, ws: WebSocket) -> None:
        await ws.accept()
        try:
            hello = await asyncio.wait_for(ws.receive_json(), 15)
        except (asyncio.TimeoutError, WebSocketDisconnect, ValueError):
            await ws.close(code=1008)
            return
        if not isinstance(hello, dict):
            await ws.close(code=1008)
            return
        name = str(hello.get("worker") or "worker")
        self.registry.trace("from_worker", name, {**hello, "token": "***"})
        owner, token_sha256 = self._worker_identity(hello)
        if hello.get("type") != "hello" or owner is None:
            msg = {"type": "error", "message": "Invalid hello or token."}
            self.registry.trace("to_worker", name, msg)
            await ws.send_json(msg)
            await ws.close(code=1008)
            return
        protocol = hello.get("protocol") or 1
        if not isinstance(protocol, int) or protocol < WORKER_PROTOCOL:
            msg = {
                "type": "error",
                "message": f"Worker protocol {protocol} is not supported: this server needs worker protocol "
                f"{WORKER_PROTOCOL}. Upgrade the worker to StatRails 0.2 or later.",
            }
            self.registry.trace("to_worker", name, msg)
            await ws.send_json(msg)
            await ws.close(code=1008)
            return

        async def send(message: dict) -> None:
            await ws.send_json(message)

        async def close(code: int) -> None:
            with contextlib.suppress(Exception):
                await ws.close(code=code)

        conn = WorkerConn(
            name=name,
            send=send,
            datasets={d["id"]: d for d in hello.get("datasets") or []},
            cards=hello.get("cards") or {},
            runtimes=hello.get("runtimes") or {},
            owner=owner,
            token_sha256=token_sha256,
            close=close,
            features=frozenset(str(f) for f in hello.get("features") or []),
        )
        try:
            self.registry.add_worker(conn)
        except HelloRefused as e:
            msg = {"type": "error", "message": str(e)}
            self.registry.trace("to_worker", name, msg)
            await ws.send_json(msg)
            await ws.close(code=1008)
            return
        welcome = {"type": "welcome"}
        self.registry.trace("to_worker", name, welcome)
        await ws.send_json(welcome)
        log.info("worker %s connected with datasets %s", name, sorted(conn.datasets))
        try:
            while True:
                message = await ws.receive_json()
                self.registry.trace("from_worker", name, message)
                if message.get("type") == "result":
                    self.registry.resolve(conn, message)
        except (WebSocketDisconnect, RuntimeError):  # RuntimeError: we closed it (token revoked)
            pass
        finally:
            self.registry.remove_worker(conn)
            log.info("worker %s disconnected", name)

    def _worker_identity(self, hello: dict) -> tuple[str | None, str | None]:
        """(owner, token sha256) for the hello's token, or (None, None) if refused.
        Local mode: the shared token, owner "local". Public mode: a live
        per-user worker token of an enabled account."""
        token = str(hello.get("token", ""))
        if self.accounts is None:
            return (LOCAL_OWNER, None) if secrets.compare_digest(token, self.token) else (None, None)
        found = self.accounts.worker_token_owner(token)
        return found if found else (None, None)

    async def _worker_still_authorized(self, conn: WorkerConn) -> bool:
        """Public mode, before each dispatch: the worker's token must still be
        live and its account enabled. If not, close the WebSocket (1008)."""
        if self.accounts is None:
            return True
        if conn.token_sha256 and self.accounts.worker_token_active(conn.token_sha256):
            return True
        log.info("worker %s of %s is no longer authorized; closing", conn.name, conn.owner)
        self.registry.remove_worker(conn)
        if conn.close is not None:
            await conn.close(1008)
        return False

    # ------------------------------------------------------------ retention

    def sweep(self) -> int:
        """Delete minimal-retention runs older than 24 h and expired OAuth rows."""
        n = self.runs.sweep_minimal()
        if self.accounts is not None:
            self.accounts.sweep_expired()
        self.sweep_runs += 1
        return n

    async def _sweep_loop(self) -> None:
        while True:
            try:
                n = await asyncio.to_thread(self.sweep)
                if n:
                    log.info("retention sweep deleted %d run(s)", n)
            except Exception:
                log.exception("retention sweep failed")
            await asyncio.sleep(self.sweep_interval)

    def asgi_app(self) -> Starlette:
        security = None
        if self.public is not None:
            # Caddy forwards api.statrails.com to 127.0.0.1; let the SDK's DNS-rebinding check accept it.
            security = TransportSecuritySettings(
                enable_dns_rebinding_protection=True,
                allowed_hosts=["127.0.0.1:*", "localhost:*", "[::1]:*", self.public.host],
                allowed_origins=["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*", self.public.public_url],
            )
        app = self.mcp.streamable_http_app(transport_security=security)
        app.router.routes.append(WebSocketRoute("/worker", self.worker_endpoint))
        if self.public is not None:
            sdk_lifespan = app.router.lifespan_context  # starts the SDK session manager; must still run

            @contextlib.asynccontextmanager
            async def lifespan(a):
                async with sdk_lifespan(a):
                    task = asyncio.create_task(self._sweep_loop())
                    try:
                        yield
                    finally:
                        task.cancel()
                        with contextlib.suppress(asyncio.CancelledError):
                            await task

            app.router.lifespan_context = lifespan
        return app


def server_token() -> str:
    token = os.environ.get("STATRAILS_TOKEN")
    if not token:
        log.warning("STATRAILS_TOKEN is not set; using the development token '%s'.", DEFAULT_TOKEN)
        token = DEFAULT_TOKEN
    return token


def create_server(**kwargs) -> StatRailsServer:
    """The server for the environment. Raises ConfigError (the CLI exits
    non-zero) for STATRAILS_AUTH=google without its settings, or with
    STATRAILS_WS_TRACE set."""
    trace = os.environ.get("STATRAILS_WS_TRACE")
    if auth_mode() == "google":
        if trace:
            raise ConfigError("STATRAILS_WS_TRACE is not allowed with STATRAILS_AUTH=google (it would log worker traffic).")
        kwargs.setdefault("public", public_config_from_env())
        kwargs.setdefault("token", "")  # no shared worker token in public mode
        return StatRailsServer(**kwargs)
    kwargs.setdefault("token", server_token())
    if trace:
        kwargs.setdefault("trace_path", Path(trace))
    return StatRailsServer(**kwargs)
