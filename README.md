# Trove

Trove is a self-hosted collector. It stores files and links as typed, linked
items in SQLite, and keeps original file content in a content-addressed blob
store.

- **Docs:** https://joshmcarthur.github.io/trove-project/
- **Specification:** [docs/spec.md](docs/spec.md)
- **Work queue:** GitHub issues on the `v1` milestone

## Run locally

Use Python 3.13 and [uv](https://docs.astral.sh/uv/). Install the workspace,
create tokens, and start Trove:

```bash
uv sync --group dev
uv run trove token create reader --scope read:all
uv run trove token create capture --scope write:capture
uv run trove run
```

Trove creates `config.sqlite3`, `data.sqlite3`, and `blobs/` in the current
directory. The server listens on `127.0.0.1:8123`. Capture a file or link at
`/ingest/`, or send it to the ingest endpoint with a `write:capture` token.
Send API tokens in an `Authorization: Bearer` header.

Use `uv run trove status` to see plugin state and recent failed activities.
Use `uv run trove claim ITEM PATH VALUE` to add a preferred claim through the
`trove.claim` service. JSON values are parsed as JSON; other values stay text.

## Optional plugins

The default install includes capture, the wall, and backup support. It does not
install optional processors. Install an optional plugin with its extra:

```bash
uv sync --extra agent
```

Available extras are `agent`, `archive`, `palette`, `pdf`, `poster`, and
`unfurl`. Add more `--extra NAME` options to install several. Any installed
plugin loads by default. Its config entry can disable it. The wall is included
by default and can review captured items without these processors.

The agent sends OpenAI-compatible Chat Completions requests in JSON mode. It
uses `OPENAI_API_KEY` or `OPENROUTER_API_KEY`, and defaults to `gpt-4o-mini`.
Its config entry can set `api_key`, `model`, and `base_url`. For OpenRouter, set
`base_url` to `https://openrouter.ai/api/v1`. For local Ollama, set it to
`http://localhost:11434/v1` and set `api_key` to `ollama` (Ollama ignores it).

## Back up and restore

Stop Trove and all other writers before backup. This is required because the
two SQLite databases are backed up separately.

```bash
uv run trove backup /safe/path/trove.tar.gz
```

The archive contains both database files and `blobs/`. Restore it into a new,
empty directory with the backup package's safe extraction helper:

```bash
uv run python -c "from trove_backup.backup import restore_tarball; restore_tarball('/safe/path/trove.tar.gz', '/safe/path/restored')"
cd /safe/path/restored
uv run --project /path/to/trove-project trove run
```

The restore helper rejects existing destinations and unsafe archive members.
Keep the archive outside `blobs/`.

## Container

The image starts `trove run --host 0.0.0.0` as an unprivileged user. Mount a
persistent volume at `/data`:

```bash
docker build -t trove .
docker run --rm -p 8123:8123 -v trove-data:/data trove
```

For a bind mount, make sure the mounted directory is writable by UID 1990.
Create tokens by running the CLI against the same volume:

```bash
docker run --rm -v trove-data:/data --entrypoint trove trove token create reader --scope read:all
```

## Development

```bash
uv sync --group dev --all-extras
uv run --all-extras playwright install chromium-headless-shell
uv run --all-extras ruff format --check .
uv run --all-extras ruff check .
uv run --all-extras pytest
```

The core container image runs the Perkeep observation and no-op tool loop as
the non-root `trove` user. It does not include optional tool dependencies such
as Pillow, Chromium, OCR or ffmpeg. Configure it with:

```bash
docker build --tag trove-core .
docker run --detach \
  --env TROVE_PERKEEP_ORIGIN=https://perkeep.example.ts.net \
  --env TROVE_PERKEEP_USERNAME=owner \
  --env TROVE_PERKEEP_PASSWORD \
  --volume trove-core-config:/var/lib/trove \
  trove-core
```

Use a secret-backed environment or orchestrator secret for the owner password;
do not copy it into an image or source file. The optional archive plugin and
Chromium are not included. Run the opt-in image test with
`TROVE_TEST_CONTAINER=1 uv run --all-extras pytest packages/trove-core/tests/test_container.py`.

`trove-perkeep` is the Perkeep protocol client. Its contract tests start the
pinned Perkeep v0.12 image in Docker. Run them with
`TROVE_TEST_PERKEEP=1 uv run --all-extras pytest packages/trove-perkeep/tests/test_perkeep_contract.py`.

Keep the core dependency set small. Plugins use the runtime plugin entry
points. Put one class in each file and follow the existing package layout.

## License

GNU GPLv3 — see [LICENSE](LICENSE).
