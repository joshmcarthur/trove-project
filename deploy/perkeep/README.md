# Perkeep sidecar

This Compose stack runs Perkeep behind Caddy on one origin. Perkeep owns `/`.
Trove is not part of the stack, and Perkeep does not need it.

`compose.yaml` pins Perkeep v0.12 and Caddy 2.10.2 by image digest.

Caddy passes the request through unchanged: Host, Authorization, redirects and
WebSocket upgrades. Perkeep checks every request with its owner password.
Caddy adds no credentials.

Perkeep is only on an internal Compose network. It has no published port and
no outbound network access. Caddy publishes `127.0.0.1:3179` only. Set
`TROVE_PERKEEP_PORT` to use another loopback port. There is no public route.

## Trust model

This deployment is for one owner. It is not an internet-facing service, and
Trove has no auth server.

- The host is trusted. Any process on the host can reach the loopback port.
- The network boundary is the tailnet. Its ACL decides which devices reach the
  host. Node sharing to another tailnet, and ACL rules or tags that admit other
  users or devices, widen that boundary.
- The Perkeep owner password is the only application credential. It gives full
  read, write, search and signing access, so give it only to the owner's
  devices and agents.

## Access over Tailscale

Tailscale gives the owner's devices an HTTPS origin. Turn on MagicDNS and HTTPS
certificates in the tailnet admin console. Then run on the host:

```bash
tailscale serve --bg 3179
```

Use the `TROVE_PERKEEP_PORT` value if you set one. Use a port target, not a
Unix socket. For a port target, `tailscale serve` keeps the Host header
([source](https://github.com/tailscale/tailscale/blob/v1.102.4/ipn/ipnlocal/serve.go#L974-L979)).
Perkeep's WebSocket origin check needs that Host. Tailscale terminates HTTPS
and passes Authorization and WebSocket upgrades. Perkeep's URLs are
origin-relative, so they work under `https://<host>.<tailnet>.ts.net/`.

The serve config persists across reboots. Check it with `tailscale serve
status`. Remove it with `tailscale serve --https=443 off`. While the stack is
down, Tailscale returns `502`.

Do not run `tailscale funnel`. Funnel publishes the route to the internet.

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

That Trove service joins the `private` network and publishes no port. Perkeep
never depends on Trove, so capture, search and the UI keep working while Trove
is stopped.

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
TROVE_TEST_PERKEEP=1 uv run --all-extras pytest packages/trove-perkeep/tests/test_perkeep_contract.py
```

<<<<<<< HEAD
The `trove-perkeep` contract test starts this stack as a separate Compose
project on a random loopback port, so every request goes through the proxy.
It checks that unauthenticated HTTP requests and WebSocket upgrades get `401`.
It checks discovery, the root redirect, the UI, upload, download, signed
claims, search, paging, WebSocket watch, and an upgrade with a non-localhost
Host. It runs `down` and `up` and checks that the blob and password remain.
It deletes its volume at the end.

The separate sidecar test also checks the loopback-only default Compose config.
It starts a separate Compose project on a free loopback port and checks
Tailscale Host and Origin forwarding through the proxy. It does not run a real
Tailscale hop.
