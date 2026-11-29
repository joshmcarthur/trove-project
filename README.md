# Trove

Trove is a self-hosted, single-user collector. Send it a file or a link and it
catalogues it into typed, linked, searchable items. Originals are never
modified.

This is a Django 6.1 rewrite. The previous Go implementation lives on the
[`legacy-go`](https://github.com/joshmcarthur/trove-project/tree/legacy-go)
branch.

- **Docs:** https://joshmcarthur.github.io/trove-project/
- **Specification:** [docs/spec.md](docs/spec.md)
- **Work queue:** GitHub issues on the `v1` milestone

Version 1 is a weekend build: ingest, a wall, palette extraction, and an agent
that fills a handful of code-declared types. Roadmap items in the spec are not
in scope.

On the `small-core` branch, local plugins go in `plugins/`. The Django-era
plugins are kept in `legacy-plugins/` as porting reference and are not loaded
by the small-core plugin registry.

## Small-core server

Install the workspace with `uv sync --group dev`. Create a reader token with
`uv run trove token create reader --scope read:all`, then start the server with
`uv run trove run`. It opens `config.sqlite3`, `data.sqlite3`, and `blobs/` in
the current directory. It binds to `127.0.0.1:8123` by default. Use `--host`,
`--port`, and `--threads` to change the server settings. Use `tailscale serve`
to publish the loopback server over Tailscale.

The HTTP and token-auth workspace plugins must both be installed and enabled.
Send tokens in the `Authorization: Bearer` header. The HTTP plugin serves
`POST /api/command`, `GET /api/subscribe`, and `GET /api/blobs/<sha>`.
Subscriptions are bounded and have no replay; reconnecting clients must read
the current state again.

The agent sends OpenAI-compatible Chat Completions requests in JSON mode. It
uses `OPENAI_API_KEY` or `OPENROUTER_API_KEY`, and defaults to `gpt-4o-mini`.
Its config entry can set `api_key`, `model`, and `base_url`. For OpenRouter, set
`base_url` to `https://openrouter.ai/api/v1`. For local Ollama, set it to
`http://localhost:11434/v1` and set `api_key` to `ollama` (Ollama ignores it).

Plugins that mount HTTP routes declare a dependency on `http` in their
manifest. During `setup`, get the HTTP plugin instance from
`trove.registry.plugins["http"].instance` and call
`add_route(entry.domain, "/path", resource)`. Routes are mounted below the
plugin's domain and are not mounted if setup fails. Routes require a bearer
token by default. Pass `public=True` only for pages or assets that must load
without a token. It applies to every method on that route. If a public request
includes an authorization header, it must contain a valid bearer token.
Protected resources must check the scopes in `request.context.auth` before
performing their own operations.

The ingest plugin serves a capture page at `/ingest/`. Enter a token with
`write:capture` to submit a file or URL. Clients can also send multipart files
or form fields to `POST /ingest/` with a bearer token. Uploads are limited to
512 MiB.

The unfurl and archive plugins process captured links. Archive uses
Playwright's headless Chromium; install it with the command below. Archive
jobs time out after 180 seconds. A hung Playwright driver or Chromium process
may remain after the worker is killed.

## Development

Python 3.13, [uv](https://docs.astral.sh/uv/), Django 6.1, Django Tasks, and
django-ox. Pin everything. Ruff, pytest, pytest-django, factory-boy, and
Zensical live in the `dev` dependency group.

```bash
uv sync --group dev
uv run playwright install chromium-headless-shell
uv run ruff format --check .
uv run ruff check .
uv run pytest
uv run zensical serve
```

`playwright install chromium-headless-shell` is Playwright's pinned browser, not
the Chrome you log into. pytest launches it for one local JS-rendered fixture.
CI installs the same browser with `--with-deps` before pytest. Without that
binary, the JS fixture test is skipped and the rest of the suite still uses
fakes.

Do not use `manage.py test`. Put Django model graphs in `tests/factories.py`.
`manage.py backup` writes a tarball; restore is unpack plus migrate. The steps
are in [docs/getting-started.md](docs/getting-started.md).

CI on pull requests to `main` runs `uv sync --frozen --group dev`, installs
`chromium-headless-shell`, then ruff format, ruff check, and pytest.

## Contributing

1. Read [docs/spec.md](docs/spec.md). Version 1 is the weekend build only.
2. Open the GitHub issue you are implementing. Issues on milestone `v1` are
   the work queue.
3. Do not implement roadmap items (MCP, embeddings, proposals, Telegram,
   purge, a native iOS app, data-defined types).
4. Follow django-for-joshmcarthur file layout (small files, one Django app)
   except where this project overrides it. Kernel packages are `models/`,
   `views/`, `forms/`, `services/`, `tasks/`, `queries/`, and `plugins/`.
   Put one class in each file, and re-export from the package `__init__.py`.

| Concern | Skill default | Trove v1 |
|---------|---------------|----------|
| Framework | Django 6 | Django 6.1 |
| Jobs | Django Tasks + django-ox | Django Tasks + django-ox (`OxTask` on `default`) |
| UI | Turbo + Stimulus | Wall is Preact + htm, vendored, no build step |
| Config | settings.py | `ConfigEntry` in the `default` database; facts in `data` |

The kernel issue must merge first: it ports the spike so the 13 core tests
pass, and other `v1` issues stay blocked until that lands. One issue per
branch.

The spike is the source for the recorder, rank rules, and plugin loading.
Do not port the spike `jobs.py` thread pool; persist derive jobs with Django
Tasks and django-ox. Storage matches the spike: two SQLite databases and a
`ConfigEntry` model, not `.storage/` JSON files.

PR titles are Conventional Commits (`feat:`, `fix:`, `docs:`). Plugins read
through the query layer and write through the recorder only.

## License

GNU GPLv3 — see [LICENSE](LICENSE).
