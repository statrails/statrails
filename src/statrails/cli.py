"""statrails command line.

  statrails server [--port 8000]
  statrails worker connect --server ws://127.0.0.1:8000/worker --token TOKEN --name laptop
                           [--cards DIR] [--datasets FILE] [--refresh]
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys

HOST = "127.0.0.1"  # v0.1 binds to localhost only


def _server(args: argparse.Namespace) -> int:
    import uvicorn

    from statrails.server.app import create_server

    srv = create_server()
    print(f"StatRails server: MCP at http://{HOST}:{args.port}/mcp, workers at ws://{HOST}:{args.port}/worker")
    print(f"Event log: {srv.events.path}")
    uvicorn.run(srv.asgi_app(), host=HOST, port=args.port, log_level=args.log_level)
    return 0


def _worker_connect(args: argparse.Namespace) -> int:
    from statrails.paths import worker_cards_dir
    from statrails.server.app import DEFAULT_TOKEN
    from statrails.worker.client import Worker
    from statrails.worker.datasets import prepare_all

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
    print(f"Preparing datasets from {args.datasets or 'the default datasets.yaml'} ...", flush=True)
    datasets = prepare_all(args.datasets, refresh=args.refresh)
    for ds in datasets.values():
        print(f"  {ds.id}: {ds.metadata['n_rows']} rows, {ds.metadata['hash'][:19]}...", flush=True)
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
    c.add_argument("--datasets", default=None, help="datasets.yaml; defaults to the one shipped with the worker.")
    c.add_argument("--refresh", action="store_true", help="Re-prepare datasets even if cached.")
    c.add_argument("--job-timeout", type=float, default=100.0)
    c.set_defaults(func=_worker_connect)
    return p


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
