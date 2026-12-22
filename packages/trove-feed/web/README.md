# Perkeep feed UI

A web app over the Perkeep HTTP API. Caddy serves it at `/feed/` on the same
origin as Perkeep. Perkeep keeps `/`. The app does not need Trove.

It targets the pinned Perkeep v0.12.

## Develop against a throwaway Perkeep

Run from the repository root. The project name `trove-dev` and port 3199 keep
this stack apart from your real archive.

```bash
npm --prefix web ci && npm --prefix web run build
```

```bash
TROVE_PERKEEP_PORT=3199 docker compose -p trove-dev -f deploy/perkeep/compose.yaml -f deploy/perkeep/compose.web.yaml up -d --wait perkeep proxy
```

Open `http://127.0.0.1:3199/feed/`. The user name is `owner`. Show the
password with:

```bash
docker compose -p trove-dev -f deploy/perkeep/compose.yaml exec perkeep cat /var/lib/perkeep/.config/perkeep/owner-password
```

Seed it with fake records:

```bash
PERKEEP_PASSWORD=$(docker compose -p trove-dev -f deploy/perkeep/compose.yaml exec -T perkeep cat /var/lib/perkeep/.config/perkeep/owner-password) uv run --all-extras python web/dev/seed.py
```

`npm --prefix web run watch` rebuilds on each change. Reload the page.

## Test

```bash
npm --prefix web test
```

The test that needs a real Perkeep runs only with `PERKEEP_ORIGIN` and
`PERKEEP_PASSWORD` set. It writes records, so point it at the throwaway stack.

## Deploy

Add `-f compose.web.yaml` to the sidecar's Compose command after a build. See
[the sidecar README](../deploy/perkeep/README.md) for the trust model.

The files at `/feed/` load without a password. They hold no archive data:
every API call still needs the Perkeep password.
