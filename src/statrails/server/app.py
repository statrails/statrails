"""StatRails server: MCP tools (streamable HTTP at /mcp) + worker WebSocket (/worker).

One process, one ASGI app. The server holds metadata only; rows stay on the
worker.
"""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
import time
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer
from starlette.applications import Starlette
from starlette.routing import WebSocketRoute
from starlette.websockets import WebSocket, WebSocketDisconnect

from statrails import __version__
from statrails.paths import TOOLKITS_DIR, card_sha256s, load_cards
from statrails.roletypes import card_roles
from statrails.search import BM25, BM25Search, filter_reasons, signature_from_metadata, tokenize
from statrails.server.eventlog import EventLog
from statrails.server.registry import JOB_TIMEOUT, Registry, WorkerConn
from statrails.server.runs import RunStore, build_audit_card
from statrails.server.validation import ValidationError, eligible_columns, validate_run

log = logging.getLogger("statrails.server")

SEARCH_FIELDS = ["title", "aliases", "description"]
DEFAULT_TOKEN = "statrails-dev"
WORKER_PROTOCOL = 2  # oldest worker protocol this server accepts

WORKER_HINT = (
    "Start a worker in another terminal: "
    "`statrails worker connect --server ws://127.0.0.1:8000/worker --token <STATRAILS_TOKEN> --name laptop`."
)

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
   runs, a standalone R script that recomputes the result from the source data.

Results:
- status "ok": report the outputs following interpretation.guide and pitfalls;
  consider follow_ups.
- status "needs_decision": the bound columns have missing values, or (paired tools,
  reason incomplete_pairs) some subjects lack a row at one of the paired visits. Tell
  the user the counts (n_missing, n_missing_by_group, or incomplete_pairs) and ask
  whether to drop those rows or subjects; only then re-call with
  na_action="complete_case". Never choose for the user silently.
- status "refused": a precondition failed or the data can't support the tool;
  explain the message and suggest the alternative it names.
- status "error": fix the call (the message says what is wrong) or call check_status.
  Reason repeated_measures means the dataset has several rows per subject (it marks a
  visit column) and the tool assumes one; use a tool from `alternatives`.
Always report n_used / n_dropped alongside results.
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
        "role_columns": {c["role"]: c["name"] for c in meta["columns"] if c.get("role")},
    }


ENDPOINT_MAX = 3  # search_tools endpoint_columns: at most this many columns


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


COLUMN_FIELDS = ("name", "label", "type", "role", "n_levels", "levels", "levels_truncated", "n_missing", "integer_valued")
DESCRIBE_ALL_MAX = 50  # describe_dataset lists every column up to this many


def _column_summary(col: dict) -> dict:
    return {k: col.get(k) for k in COLUMN_FIELDS if col.get(k) is not None}


class StatRailsServer:
    def __init__(
        self,
        token: str,
        cards_dir: Path = TOOLKITS_DIR,
        log_path: Path | None = None,
        trace_path: Path | None = None,
        job_timeout: float = JOB_TIMEOUT,
        runs_dir: Path | None = None,
    ):
        self.token = token
        self.cards = load_cards(cards_dir)
        self.card_sha256 = card_sha256s(cards_dir)
        self.runs = RunStore(runs_dir)
        self.search_index = BM25Search(self.cards, SEARCH_FIELDS)
        self.registry = Registry(trace_path=trace_path)
        self.events = EventLog(log_path)
        self.job_timeout = job_timeout
        self.mcp = MCPServer(name="statrails", instructions=INSTRUCTIONS, version=__version__)
        self._register_tools()

    # ------------------------------------------------------------- MCP tools

    def _register_tools(self) -> None:
        mcp = self.mcp

        @mcp.tool()
        async def check_status() -> dict:
            """Show connected workers and the catalog of datasets they serve (description, rows,
            number of columns, hash, and the role-marked columns). Call this first; use
            describe_dataset for a dataset's columns."""
            return self.check_status()

        @mcp.tool()
        async def describe_dataset(dataset_id: str, query: str | None = None, columns: list[str] | None = None,
                                   k: int = 20) -> dict:
            """Describe a dataset's columns: name, label, type, column role, levels, missing
            counts. With no filter it lists every column of a dataset with up to 50 columns
            (only the role columns for larger ones). `query` searches column names and labels
            (e.g. "hemoglobin", "time to progression") and returns the best k; `columns` looks
            up exact column names."""
            return self.describe_dataset(dataset_id, query, columns, k)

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
            return self.search_tools(query, dataset_id, k, user_question, endpoint_columns)

        @mcp.tool()
        async def run_tool(
            tool_id: str,
            dataset_id: str,
            roles: dict[str, str | list[str]],
            args: dict[str, Any] | None = None,
            na_action: str = "refuse",
        ) -> dict:
            """Run a tool on a dataset. `roles` binds the tool's data roles to column names, e.g.
            {"time": "time", "event": "event", "group": "sex"}; covariate and strata take a list.
            `args` are the tool's arguments (see search_tools). `na_action` is "refuse" (default)
            or "complete_case"; only use "complete_case" after the user agreed to drop rows with
            missing values."""
            return await self.run_tool(tool_id, dataset_id, roles, args, na_action)

        @mcp.tool()
        async def export_run(run_id: str, include_script: bool = True) -> dict:
            """Get the audit card of an earlier run_tool call and, for ok runs, a standalone R
            script that recomputes its result from the source data (no StatRails needed). Use it
            when the user asks how a result was computed or wants to rerun it. `run_id` is the
            run_id returned by run_tool."""
            return self.export_run(run_id, include_script)

    def export_run(self, run_id: str, include_script: bool = True) -> dict:
        event = {"mcp_tool": "export_run", "run_id": run_id, "include_script": include_script}
        run = self.runs.load(run_id)
        if run is None:
            self.events.append({**event, "status": "error", "reason": "unknown_run"})
            return {"status": "error", "reason": "unknown_run",
                    "message": f"No run '{run_id}'. Use the run_id returned by run_tool."}
        out = {"status": "ok", "run_id": run_id, "audit": run["audit"], "paths": run["paths"]}
        if include_script:
            out["script"] = run["script"]
            if run["script"] is None:
                out["script_note"] = "Only runs with status ok have an exported script."
            else:
                out["script_usage"] = ("Save as script.R and run it from the StatRails repo root with "
                                       "`pixi run Rscript script.R`; it needs only the pinned R packages.")
        self.events.append({**event, "status": "ok", "has_script": run["script"] is not None})
        return out

    def check_status(self) -> dict:
        workers = [
            {"name": w.name, "connected_at": w.connected_at, "datasets": sorted(w.datasets)}
            for w in self.registry.workers.values()
        ]
        datasets = [_dataset_summary(worker, meta) for worker, meta in self.registry.all_datasets()]
        if not workers:
            next_steps = f"No worker is connected, so no datasets are available. {WORKER_HINT}"
        else:
            next_steps = ("Call search_tools(query, dataset_id) with the analysis question, then run_tool. "
                          "Use describe_dataset(dataset_id, query=...) to find columns.")
        self.events.append({"mcp_tool": "check_status", "status": "ok", "n_workers": len(workers),
                            "datasets": [d["id"] for d in datasets]})
        return {"workers": workers, "datasets": datasets, "n_tools": len(self.cards), "next_steps": next_steps}

    def describe_dataset(self, dataset_id: str, query: str | None = None, columns: list[str] | None = None,
                         k: int = 20) -> dict:
        event = {"mcp_tool": "describe_dataset", "dataset_id": dataset_id, "query": query, "columns": columns, "k": k}
        found = self._dataset_or_error(dataset_id)
        if isinstance(found, dict):
            self.events.append({**event, "status": "error", "reason": found["reason"]})
            return found
        _, meta = found
        cols = meta["columns"]
        by_name = {c["name"]: c for c in cols}
        out = {"status": "ok", "dataset_id": dataset_id, "n_columns": len(cols)}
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
        self.events.append({**event, "status": "ok", "returned": [c["name"] for c in out["columns"]]})
        return out

    def _dataset_or_error(self, dataset_id: str) -> tuple[WorkerConn, dict] | dict:
        found = self.registry.dataset(dataset_id)
        if found is not None:
            return found
        if not self.registry.workers:
            return {
                "status": "error",
                "reason": "no_worker",
                "message": f"No worker is connected, so dataset '{dataset_id}' is not available. "
                f"Call check_status to see connected workers and datasets. {WORKER_HINT}",
            }
        available = sorted(self.registry.dataset_owner)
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
                     endpoint_columns: list[str] | None = None) -> dict:
        event = {"mcp_tool": "search_tools", "query": query, "dataset_id": dataset_id, "k": k,
                 "user_question": user_question}
        if endpoint_columns is not None:
            event["endpoint_columns"] = endpoint_columns
        found = self._dataset_or_error(dataset_id)
        if isinstance(found, dict):
            self.events.append({**event, "status": "error", "reason": found["reason"]})
            return found
        _, meta = found
        problem = _endpoint_problem(endpoint_columns, meta)
        if problem:
            self.events.append({**event, "status": "error", "reason": "invalid_arguments"})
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
        self.events.append({**event, "status": "ok", "results": [r["id"] for r in result["results"]],
                            "scores": [r["score"] for r in result["results"]],
                            "filtered_out": [f["id"] for f in result["filtered_out"]]})
        return result

    async def run_tool(self, tool_id: str, dataset_id: str, roles: dict | None, args: dict | None, na_action: str | None) -> dict:
        started = time.perf_counter()
        event: dict[str, Any] = {
            "event_id": self.events.new_id(),
            "mcp_tool": "run_tool",
            "tool_id": tool_id,
            "dataset_id": dataset_id,
            "roles": roles,
            "args": args,
            "na_action": na_action,
            "dispatched": False,
        }
        response: dict[str, Any] = {"status": "error", "reason": "internal_error", "message": "Unexpected server error."}
        try:
            response = await self._run_tool(event, tool_id, dataset_id, roles, args, na_action)
        except Exception as e:  # logged below; the event is still written
            log.exception("run_tool failed")
            response = {"status": "error", "reason": "internal_error", "message": f"{type(e).__name__}: {e}"}
        finally:
            event["status"] = response.get("status")
            if response.get("reason"):
                event["reason"] = response["reason"]
            if response.get("message"):
                event["message"] = response["message"]
            event.setdefault("timings", {})["server_seconds"] = round(time.perf_counter() - started, 3)
            self.events.append(event)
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

    async def _run_tool(self, event: dict, tool_id: str, dataset_id: str, roles, args, na_action) -> dict:
        card = self.cards.get(tool_id)
        if card is None:
            return {"status": "error", "reason": "unknown_tool",
                    "message": f"No tool '{tool_id}'. Use search_tools to find tool ids."}
        found = self._dataset_or_error(dataset_id)
        if isinstance(found, dict):
            return found
        conn, meta = found
        try:
            roles_n = validate_run(card, meta, roles, args, na_action, alternatives=self._visit_tools(card))
        except ValidationError as e:
            return {"status": "error", "reason": e.reason, "message": " ".join(e.messages), "errors": e.messages,
                    **e.extra}

        job = {
            "type": "job",
            "tool_id": tool_id,
            "card_version": card["version"],
            "dataset_id": dataset_id,
            "roles": {r: (c if r in ("covariate", "strata") else c[0]) for r, c in roles_n.items()},
            "args": args or {},
            "na_action": na_action or "refuse",
            "run_id": event["event_id"],
        }
        event.update({"dispatched": True, "worker": conn.name, "card_version": card["version"],
                      "dataset_hash": meta.get("hash")})
        started = time.perf_counter()
        try:
            result, _ = await self.registry.dispatch(conn, job, self.job_timeout)
        except asyncio.TimeoutError:
            result = {"response": {"status": "error", "reason": "timeout",
                                   "message": f"The worker did not answer within {self.job_timeout:.0f} s."}}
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
            response=r, timings=event["timings"],
        )
        script = r.get("script") if r.get("status") == "ok" else None
        event["run_files"] = self.runs.write(audit, script)
        event.update({k: r.get(k) for k in ("versions", "outputs", "warnings", "n_used", "n_dropped", "checks")})

        response = {k: r.get(k) for k in ("status", "reason", "message") if r.get(k) is not None}
        response.update({
            "tool_id": tool_id,
            "card_version": card["version"],
            "dataset_id": dataset_id,
            "dataset_hash": meta.get("hash"),
            "roles": job["roles"],
            "args": job["args"],
            "na_action": job["na_action"],
            "outputs": r.get("outputs") or [],
            "warnings": r.get("warnings") or [],
            "checks": r.get("checks") or [],
            "n_used": r.get("n_used"),
            "n_dropped": r.get("n_dropped"),
        })
        for key in ("n_missing", "n_missing_by_group", "group_column", "allowed_na_actions", "check", "implementation",
                    "incomplete_pairs", "redirect"):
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
        name = str(hello.get("worker") or "worker")
        self.registry.trace("from_worker", name, {**hello, "token": "***"})
        if hello.get("type") != "hello" or not secrets.compare_digest(str(hello.get("token", "")), self.token):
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

        conn = WorkerConn(
            name=name,
            send=send,
            datasets={d["id"]: d for d in hello.get("datasets") or []},
            cards=hello.get("cards") or {},
            runtimes=hello.get("runtimes") or {},
        )
        self.registry.add_worker(conn)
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
        except WebSocketDisconnect:
            pass
        finally:
            self.registry.remove_worker(conn)
            log.info("worker %s disconnected", name)

    def asgi_app(self) -> Starlette:
        app = self.mcp.streamable_http_app()
        app.router.routes.append(WebSocketRoute("/worker", self.worker_endpoint))
        return app


def server_token() -> str:
    token = os.environ.get("STATRAILS_TOKEN")
    if not token:
        log.warning("STATRAILS_TOKEN is not set; using the development token '%s'.", DEFAULT_TOKEN)
        token = DEFAULT_TOKEN
    return token


def create_server(**kwargs) -> StatRailsServer:
    trace = os.environ.get("STATRAILS_WS_TRACE")
    kwargs.setdefault("token", server_token())
    if trace:
        kwargs.setdefault("trace_path", Path(trace))
    return StatRailsServer(**kwargs)
