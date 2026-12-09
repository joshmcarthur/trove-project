# Trove

Trove is a self-hosted Perkeep-backed collector. Perkeep owns blobs,
permanodes, claims, index, search, signing state, and archive operations.
Trove observes bounded record context, selects zero or more tools, and writes
derived claims back to Perkeep.

- **Docs:** https://joshmcarthur.github.io/trove-project/
- **Specification:** [docs/spec.md](docs/spec.md)
- **Migration gate:** [docs/migration-and-rollback.md](docs/migration-and-rollback.md)

## Run

Start the Perkeep/Caddy sidecar:

```bash
docker compose -f deploy/perkeep/compose.yaml up --detach --wait
```

Perkeep remains usable at `/` while Trove is absent. Open
`http://127.0.0.1:3179/ui/` for the Perkeep UI.

Start the Trove runtime through the same Compose stack. It is not a mandatory
ingest service and has no public route or Trove auth server.

## Derived tools

Core images contain only `trove-decisions`, `trove-perkeep` and the `trove-perkeep-runtime` script. `trove-perkeep` owns the script and the `trove.plugins` interface. `trove-decisions` is its first plugin.
Derived images add one or more tool packages:

- `trove-tool-colours`: `extract_colours@1`.
- `trove-tool-ocr`: `ocr@1`.

Both tools use the `trove.decisions.tools` entry-point contract. Add a tool issue from
`.github/ISSUE_TEMPLATE/tool.yml` when proposing another derived tool.

## Development

```bash
uv sync --group dev
uv run ruff format --check .
uv run ruff check packages/trove-decisions packages/trove-perkeep packages/trove-tool-colours packages/trove-tool-ocr deploy
uv run --all-extras pytest
uv run zensical build
```

Tests that need a real Perkeep carry the `perkeep` marker and run only with
`TROVE_TEST_PERKEEP=1` (needs Docker). Without it they are skipped and pytest
prints a warning that the full suite did not run.

Perkeep contract and container tests:

```bash
TROVE_TEST_PERKEEP=1 uv run --all-extras pytest packages

TROVE_TEST_CONTAINER=1 uv run --all-extras pytest \
  deploy/perkeep/test_sidecar.py
```

## License

GNU GPLv3 — see [LICENSE](LICENSE).
