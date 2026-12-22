# Perkeep feed UI

A web app over the Perkeep HTTP API, for the pinned Perkeep v0.12. The
`trove-feed` package serves its build at `/trove/feed/`, on the same origin as
Perkeep. The browser calls Perkeep itself, so the app reads no data from Trove.

## Develop against a throwaway Perkeep

Run from the repository root. The project name `trove-dev` and port 3199 keep
this stack apart from your real archive.

```bash
TROVE_PERKEEP_PORT=3199 docker compose -p trove-dev -f deploy/perkeep/compose.yaml up -d --wait perkeep proxy
```

```bash
npm --prefix packages/trove-feed/web ci && npm --prefix packages/trove-feed/web run dev
```

Open `http://localhost:5173/trove/feed/`. The dev server passes every other path
to the throwaway Perkeep (`PERKEEP_ORIGIN` changes it). It does not send the
security headers that `trove-feed` sends.

The user name is `owner`. Show the password with:

```bash
docker compose -p trove-dev -f deploy/perkeep/compose.yaml exec perkeep cat /var/lib/perkeep/.config/perkeep/owner-password
```

Seed it with fake records:

```bash
PERKEEP_PASSWORD=$(docker compose -p trove-dev -f deploy/perkeep/compose.yaml exec -T perkeep cat /var/lib/perkeep/.config/perkeep/owner-password) uv run --all-extras python packages/trove-feed/web/dev/seed.py
```

## Test

```bash
npm --prefix packages/trove-feed/web test
```

The test that needs a real Perkeep runs only with `PERKEEP_ORIGIN` and
`PERKEEP_PASSWORD` set. It writes records, so point it at the throwaway stack.

## Deploy

The `full` Trove image builds the app. To try your checkout in the whole stack,
build the image and name it with `TROVE_IMAGE`:

```bash
docker build --target full -t trove:dev .
```
