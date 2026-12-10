"""statrails command line.

  statrails server [--port 8000]
  statrails worker connect --server ws://127.0.0.1:8000/worker --token TOKEN --name laptop
                           [--cards DIR] [--datasets FILE] [--refresh]
  statrails admin invite EMAIL [--retention minimal] | disable EMAIL | list
  statrails admin worker-token issue EMAIL --label NAME | revoke PREFIX | list
  statrails admin purge EMAIL      (server must be stopped)
  statrails data init FILE [--id ID] | check [ID...] | confirm ID [--by NAME] | list | export ID DIR
                                   (all take --datasets FILE)

The server binds 127.0.0.1 in both modes; in public mode (STATRAILS_AUTH=google)
Caddy terminates TLS in front of it.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys

HOST = "127.0.0.1"  # binds to localhost only, in both modes (Caddy fronts public mode)


def _server(args: argparse.Namespace) -> int:
    import uvicorn

    from statrails.server.app import WS_MAX_SIZE, ConfigError, create_server
    from statrails.server.runlock import ServerLock

    try:
        srv = create_server()
    except ConfigError as e:
        print(f"Cannot start the server: {e}", file=sys.stderr)
        return 2
    lock = ServerLock()
    if not lock.acquire():
        if srv.public is not None:
            print(f"Another StatRails server holds {lock.path}; stop it first.", file=sys.stderr)
            return 2
        logging.getLogger("statrails.server").warning("another server is running with the same STATRAILS_HOME")
    mode = f"public mode for {srv.public.public_url}" if srv.public else "local mode"
    print(f"StatRails server ({mode}): MCP at http://{HOST}:{args.port}/mcp, workers at ws://{HOST}:{args.port}/worker")
    print(f"Event log: {srv.events.path}")
    try:
        uvicorn.run(srv.asgi_app(), host=HOST, port=args.port, log_level=args.log_level, ws_max_size=WS_MAX_SIZE)
    finally:
        lock.release()
    return 0


def _admin(args: argparse.Namespace) -> int:
    from statrails.server.accounts import AccountError, Accounts

    accounts = Accounts()
    try:
        return args.admin_func(args, accounts)
    except AccountError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1


def _admin_invite(args, accounts) -> int:
    u = accounts.invite(args.email, retention=args.retention)
    print(f"Invited {u['email']} (status {u['status']}, retention {u['retention']}). "
          "Also add them as a test user on the Google OAuth consent screen.")
    return 0


def _admin_disable(args, accounts) -> int:
    u = accounts.disable(args.email)
    print(f"Disabled {u['email']}: their sign-ins, access tokens and workers stop working.")
    return 0


def _admin_list(args, accounts) -> int:
    users = accounts.users()
    if not users:
        print("No users.")
    for u in users:
        signed_in = "signed in" if u["google_sub"] else "never signed in"
        print(f"{u['email']:40} {u['status']:9} retention={u['retention']:8} {signed_in}")
    return 0


def _token_issue(args, accounts) -> int:
    token = accounts.issue_worker_token(args.email, args.label)
    print("Worker token (shown once; give it to the user over a private channel):")
    print(token)
    return 0


def _token_revoke(args, accounts) -> int:
    t = accounts.revoke_worker_token(args.prefix)
    print(f"Revoked token {t['sha256'][:12]} ({t['email']}, label {t['label']}). "
          "A connected worker using it is cut off at its next job.")
    return 0


def _token_list(args, accounts) -> int:
    tokens = accounts.worker_tokens()
    if not tokens:
        print("No worker tokens.")
    for t in tokens:
        state = "revoked" if t["revoked"] else "live"
        print(f"{t['sha256'][:12]}  {t['email']:40} {t['label']:20} {state}")
    return 0


def _admin_purge(args, accounts) -> int:
    from statrails.server.accounts import normalize_email
    from statrails.server.eventlog import EventLog
    from statrails.server.runlock import ServerLock
    from statrails.server.runs import RunStore, purge_user

    email = normalize_email(args.email)
    lock = ServerLock()
    if not lock.acquire():
        print("The StatRails server is running; stop it before purging (it writes the event log).", file=sys.stderr)
        return 2
    try:
        out = purge_user(email, EventLog(), RunStore())
    finally:
        lock.release()
    print(f"Purged {email}: {out['event_lines_removed']} event-log line(s), {out['runs_removed']} run(s). "
          "The account is kept; use `statrails admin disable` to cut access.")
    return 0


def _worker_connect(args: argparse.Namespace) -> int:
    from statrails.paths import worker_cards_dir
    from statrails.server.app import DEFAULT_TOKEN
    from statrails.worker.client import Worker
    from statrails.worker.datasets import datasets_path, prepare_all

    from statrails.worker.runtimes import default_runtimes

    token = args.token or os.environ.get("STATRAILS_TOKEN") or DEFAULT_TOKEN
    cards = worker_cards_dir(args.cards)
    try:
        runtimes = default_runtimes()
        for rt in runtimes.values():
            d = rt.describe()
            where = f"pixi env '{d['env_name']}'" if d["managed"] else f"{d['rscript']} (unmanaged)"
            print(f"Runtime {d['name']}: R {d['r_version']} from {where}", flush=True)
    except RuntimeError as e:
        print(f"Cannot start the R runtime: {e}", file=sys.stderr)
        return 2
    path = datasets_path(args.datasets)
    print(f"Preparing datasets from {path} ...", flush=True)
    datasets = prepare_all(path, refresh=args.refresh)
    for ds in datasets.values():
        print(f"  {ds.id}: {ds.metadata['n_rows']} rows, {ds.metadata['status']}, {ds.metadata['hash'][:21]}...",
              flush=True)
    print(f"Cards: {cards}", flush=True)
    worker = Worker(args.server, token, args.name, datasets, cards, job_timeout=args.job_timeout, runtimes=runtimes)
    try:
        asyncio.run(worker.run_forever())
    except PermissionError:
        return 2
    except KeyboardInterrupt:
        pass
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="statrails", description="StatRails server and worker.")
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("server", help="Run the MCP server + worker endpoint on 127.0.0.1.")
    s.add_argument("--port", type=int, default=8000)
    s.add_argument("--log-level", default="info", choices=["debug", "info", "warning", "error"])
    s.set_defaults(func=_server)

    w = sub.add_parser("worker", help="Worker commands.")
    wsub = w.add_subparsers(dest="worker_command", required=True)
    c = wsub.add_parser("connect", help="Prepare datasets and connect to a server.")
    c.add_argument("--server", default=f"ws://{HOST}:8000/worker")
    c.add_argument("--token", default=None, help="Defaults to $STATRAILS_TOKEN.")
    c.add_argument("--name", default="laptop")
    c.add_argument("--cards", default=None, help="Card directory; defaults to $STATRAILS_CARDS, then toolkits/.")
    c.add_argument("--datasets", default=None, help="datasets.yaml; defaults to $STATRAILS_DATASETS, then "
                   "~/.statrails/datasets.yaml if it exists, then the demo file shipped with the worker.")
    c.add_argument("--refresh", action="store_true", help="Re-prepare datasets even if cached.")
    c.add_argument("--job-timeout", type=float, default=100.0)
    c.set_defaults(func=_worker_connect)

    a = sub.add_parser("admin", help="Accounts for public mode (run on the server machine).")
    a.set_defaults(func=_admin)
    asub = a.add_subparsers(dest="admin_command", required=True)
    inv = asub.add_parser("invite", help="Invite a Google account email.")
    inv.add_argument("email")
    inv.add_argument("--retention", choices=["full", "minimal"], default="full")
    inv.set_defaults(admin_func=_admin_invite)
    dis = asub.add_parser("disable", help="Disable a user (sign-in, tokens and workers).")
    dis.add_argument("email")
    dis.set_defaults(admin_func=_admin_disable)
    asub.add_parser("list", help="List users.").set_defaults(admin_func=_admin_list)
    wt = asub.add_parser("worker-token", help="Worker tokens.")
    wtsub = wt.add_subparsers(dest="token_command", required=True)
    iss = wtsub.add_parser("issue", help="Issue a worker token (printed once).")
    iss.add_argument("email")
    iss.add_argument("--label", required=True)
    iss.set_defaults(admin_func=_token_issue)
    rev = wtsub.add_parser("revoke", help="Revoke a token by the id prefix shown in `list`.")
    rev.add_argument("prefix")
    rev.set_defaults(admin_func=_token_revoke)
    wtsub.add_parser("list", help="List worker tokens.").set_defaults(admin_func=_token_list)
    pur = asub.add_parser("purge", help="Delete a user's event-log lines and runs (server must be stopped).")
    pur.add_argument("email")
    pur.set_defaults(admin_func=_admin_purge)

    from statrails.data.cli import add_parser as add_data_parser
    add_data_parser(sub)
    return p


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
