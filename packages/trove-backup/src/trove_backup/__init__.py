from pathlib import Path

from .backup import write_tarball


def register(commands):
    parser = commands.add_parser(
        "backup",
        help="Back up both databases and blobs.",
        description="Stop Trove and all other writers before creating a backup.",
    )
    parser.add_argument("output", type=Path)
    parser.set_defaults(cli_handler=_backup)


def _backup(args):
    write_tarball(
        args.output,
        config_path="config.sqlite3",
        data_path="data.sqlite3",
        blob_dir=Path("blobs"),
    )
    print(args.output)
