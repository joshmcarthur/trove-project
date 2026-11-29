import argparse
from contextlib import ExitStack
from pathlib import Path

from .config_store import ConfigStore
from .file_blobs import FileBlobs
from .sqlite_store import SqliteStore
from .trove import Trove


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="trove")
    commands = parser.add_subparsers(dest="command", required=True)
    token = commands.add_parser("token")
    token_commands = token.add_subparsers(dest="action", required=True)

    create = token_commands.add_parser("create")
    create.add_argument("name")
    create.add_argument(
        "--scope",
        required=True,
        choices=("read:all", "write:capture"),
    )
    create.add_argument("--url")
    token_commands.add_parser("list")
    revoke = token_commands.add_parser("revoke")
    revoke.add_argument("name")

    run = commands.add_parser("run")
    run.add_argument("--host", default="127.0.0.1")
    run.add_argument("--port", type=int, default=8123)
    run.add_argument("--threads", type=int, default=16)

    args = parser.parse_args(argv)
    if args.command == "run":
        if not 1 <= args.port <= 65535:
            parser.error("--port must be between 1 and 65535")
        if args.threads < 2:
            parser.error("--threads must be at least 2")
        _run(args.host, args.port, args.threads)
        return

    store = ConfigStore(Path("config.sqlite3"))
    try:
        if args.action == "create":
            try:
                raw = store.create_token(args.name, {args.scope})
            except ValueError as error:
                parser.error(str(error))
            if args.url:
                print(f"{args.url.rstrip('/')}/wall/#token={raw}")
            else:
                print(raw)
        elif args.action == "list":
            for name, scopes, created in store.tokens():
                print(f"{name}\t{','.join(sorted(scopes))}\t{created.isoformat()}")
        elif args.action == "revoke":
            if not store.revoke_token(args.name):
                parser.error(f"token not found: {args.name}")
    finally:
        store.close()


def _run(host: str, port: int, threads: int) -> None:
    with ExitStack() as stack:
        config = ConfigStore(Path("config.sqlite3"))
        stack.callback(config.close)
        facts = SqliteStore(Path("data.sqlite3"))
        stack.callback(facts.close)
        trove = Trove(facts=facts, blobs=FileBlobs(Path("blobs"), facts), config=config)
        plugins = trove.registry.load()
        http = plugins.get("http")
        if http is None or http.status != "loaded":
            raise RuntimeError("HTTP plugin is unavailable")
        serve = getattr(http.instance, "run", None)
        if not callable(serve):
            raise RuntimeError("HTTP plugin cannot serve requests")
        trove.scheduler.start()
        stack.callback(trove.scheduler.stop)
        serve(host=host, port=port, threads=threads)
