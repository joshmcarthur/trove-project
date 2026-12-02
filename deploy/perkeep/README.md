# Perkeep sidecar

This Compose stack runs Perkeep behind Caddy on one origin. Perkeep owns `/`.
Trove is not part of the stack, and Perkeep does not need it.

- Perkeep v0.12:
  `ghcr.io/perkeep/perkeep@sha256:742fa93e8c1e30a6f44a4ac6e5c98770ca8e56ff3ce968e1091b86ba61f8ea2a`
- Caddy 2.10.2-alpine:
  `caddy@sha256:4c6e91c6ed0e2fa03efd5b44747b625fec79bc9cd06ac5235a779726618e530d`

Caddy passes the request through unchanged: Host, Authorization, redirects and
WebSocket upgrades. Perkeep checks every request with its owner password.
Caddy adds no credentials.

Perkeep is only on an internal Compose network. It has no published port and
no outbound network access. Caddy publishes `127.0.0.1:3179` only. Set
`TROVE_PERKEEP_PORT` to use another loopback port. There is no public route.

## Start

Run from the repository root:

```bash
docker compose -f deploy/perkeep/compose.yaml up --detach --wait
```

On the first start, Perkeep creates the owner password and the signing key in
the `trove-perkeep_perkeep-data` volume. Caddy starts after the Perkeep health
check passes. A later Trove service must use the same order:

```yaml
depends_on:
  perkeep:
    condition: service_healthy
```

Open `http://127.0.0.1:3179/ui/`. The username is `owner`. Show the password
with:

```bash
docker compose -f deploy/perkeep/compose.yaml exec perkeep cat /var/lib/perkeep/.config/perkeep/owner-password
```

Discovery is at `http://127.0.0.1:3179/?camli.mode=config`.

## Health and logs

```bash
docker compose -f deploy/perkeep/compose.yaml ps
docker compose -f deploy/perkeep/compose.yaml logs --no-color perkeep proxy
```

Each health check passes when its service accepts connections. Perkeep
listens only after it loads its config and index.

## Stop

```bash
docker compose -f deploy/perkeep/compose.yaml down
```

This removes the containers. It keeps the volume, the password and the signing
key. `up` starts the same archive again.

## Back up

Stop the stack, then copy the complete `trove-perkeep_perkeep-data` volume. The
volume holds the blobs, the index, the owner password and the private signing
key. Treat every copy as secret.

## Delete everything

```bash
docker compose -f deploy/perkeep/compose.yaml down --volumes
```

This deletes the archive, the password and the signing key. You cannot undo it.

## Test

```bash
TROVE_TEST_CONTAINER=1 uv run --all-extras pytest deploy/perkeep/test_sidecar.py
```

The test starts a separate Compose project on a free loopback port. Through
the proxy, it checks that unauthenticated requests and WebSocket upgrades get
`401`. It then checks discovery, the root redirect, the UI, upload, download,
signing, verification, search and an authenticated WebSocket upgrade with a
non-localhost Host. It runs `down` and `up` and checks that the blob and
password remain. It deletes its volume at the end.
