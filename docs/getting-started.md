# Getting started

Trove stores captured files and links as typed, linked items. It keeps file
content in a blob directory and metadata in two SQLite databases.

## Install and start

Install Python 3.13 and [uv](https://docs.astral.sh/uv/), then run:

```bash
uv sync --group dev
uv run trove token create reader --scope read:all
uv run trove token create capture --scope write:capture
uv run trove run
```

Trove stores `config.sqlite3`, `data.sqlite3`, and `blobs/` in its current
directory. The server listens on `127.0.0.1:8123`. Add `--host 0.0.0.0` to
serve on other interfaces. Use a firewall or a private network when you do
this.

The `reader` token can read items and blobs. The `capture` token can submit
files and links at `/ingest/`. Send the token in an `Authorization: Bearer`
header when you use the API.

The default install also includes the wall for review. Optional processors do
not install by default. To add one, run `uv sync --extra NAME`, for example:

```bash
uv sync --extra palette
```

The available extras are `agent`, `archive`, `palette`, `pdf`, `poster`, and
`unfurl`. Add more `--extra NAME` options to install several. An installed
plugin loads by default unless its config entry disables it.

## Operations

`trove status` shows loaded plugin states and recent failed activities.
`trove claim ITEM PATH VALUE` adds a preferred claim through the core claim
service. Trove parses `VALUE` as JSON when valid JSON; otherwise it stores it
as text.

Stop Trove and all other writers before a backup. The command writes one
gzip-compressed tar archive with `config.sqlite3`, `data.sqlite3`, and the
files in `blobs/`:

```bash
uv run trove backup /safe/path/trove.tar.gz
```

The two SQLite databases are read separately. Stop all writers so the backup
does not capture changes at different points in time. Keep the archive outside
the blob directory.

Restore into a new directory. The helper rejects an existing destination,
missing database files, and unsafe archive members:

```bash
uv run python -c "from trove_backup.backup import restore_tarball; restore_tarball('/safe/path/trove.tar.gz', '/safe/path/restored')"
cd /safe/path/restored
uv run --project /path/to/trove-project trove run
```

Check the restored wall and open a known blob before you resume normal use.
Do not run Trove against the backup while extraction is in progress.

## Container

Build the image from the repository root and mount persistent storage at
`/data`:

```bash
docker build -t trove .
docker run --rm -p 8123:8123 -v trove-data:/data trove
```

The image starts `trove run --host 0.0.0.0` as UID 1990. A bind-mounted
directory must be writable by that user. The default image does not include
the optional archive plugin or Chromium. The archive plugin uses Playwright's
pinned Chromium, installed separately in a development environment as shown
in Checks.

To run Perkeep as a separate sidecar at the origin root, see the
[Perkeep sidecar README](https://github.com/joshmcarthur/trove-project/blob/main/deploy/perkeep/README.md).

## Checks

```bash
uv sync --group dev --all-extras
uv run --all-extras playwright install chromium-headless-shell
uv run --all-extras ruff format --check .
uv run --all-extras ruff check .
uv run --all-extras pytest
```
