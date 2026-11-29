import argparse
from pathlib import Path

from .config_store import ConfigStore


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

    args = parser.parse_args(argv)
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
