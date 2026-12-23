# Perkeep sidecar

This Compose stack runs Perkeep behind Caddy on one origin. Perkeep owns `/`.
Trove also runs in the stack, but Perkeep does not depend on it.

`compose.yaml` pins Caddy 2.10.2 by image digest. It builds Perkeep v0.12 with
one fix from `perkeep.Dockerfile`: in v0.12 a claims request that meets a write
can stop all searches until Perkeep restarts. The first start compiles Perkeep,
which takes some minutes and needs network access to GitHub, the container
registries and the Go module proxy. To move
an existing stack to this image, back it up, then run
`docker compose -f deploy/perkeep/compose.yaml up --detach --build --wait`.

Caddy passes a request to Perkeep unchanged: Host, Authorization, redirects and
WebSocket upgrades. Perkeep checks every request with its owner password.
Caddy adds no credentials.

Caddy sends `/trove/*` to the `trove` service instead. See "Feed" and "MCP
server" below.

Perkeep and Trove share an internal Compose network and a separate network for
internet egress. Neither publishes a port or joins Caddy's public network.
Caddy publishes `127.0.0.1:3179` only. Set `TROVE_PERKEEP_PORT` to use another
loopback port. There is no public route.

## Trust model

This deployment is for one owner. It is not an internet-facing service, and
Trove has no auth server.

- The host is trusted. Any process on the host can reach the loopback port.
- The network boundary is the tailnet. Its ACL decides which devices reach the
  host. Node sharing to another tailnet, and ACL rules or tags that admit other
  users or devices, widen that boundary.
- The Perkeep owner password gives full read, write, search and signing access,
  so give it only to the owner's devices and agents.
- The Trove server does no sign-in of its own. Each app under `/trove/` does its
  own. Caddy removes every `Authorization` header except a bearer token before a
  request reaches Trove, so a browser does not hand it the Perkeep password.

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
check passes. Trove starts after the proxy is healthy:

```yaml
depends_on:
  proxy:
    condition: service_healthy
```

Trove joins the `private` and `egress` networks and publishes no port. Perkeep
never depends on Trove, so capture, search and the UI keep working while Trove
is stopped.

The iOS share extension and `Capture to Trove` App Intent use Perkeep directly.
Configure the Tailscale HTTPS origin, owner username, and owner password in the
Trove app. The app keeps the password in the shared device Keychain. It does
not use `/ingest/`, Trove bearer tokens, or the vivify password.
Open `http://127.0.0.1:3179/ui/`. The username is `owner`. Show the password
with:

```bash
docker compose -f deploy/perkeep/compose.yaml exec perkeep cat /var/lib/perkeep/.config/perkeep/owner-password
```

Discovery is at `http://127.0.0.1:3179/?camli.mode=config`.

## Optional decision providers

The core runtime does not include provider SDKs or API credentials. Install a
provider package in a derived runtime image. The OpenRouter-derived image uses:

```bash
docker build \
  --build-arg TROVE_CORE_IMAGE=trove-core:local \
  -f deploy/tool-images/Dockerfile.openrouter \
  -t trove-openrouter:local .
```

Configure model decisions with provider-neutral environment variables:

```bash
TROVE_DECISION_PROVIDER=openrouter
TROVE_DECISION_MODEL=google/gemini-decision-1
TROVE_DECISION_API_KEY_FILE=/run/secrets/openrouter-api-key
TROVE_DECISION_OPTIONS='{"mode":"decisions","threshold":0.5}'
```

Keep API keys outside source control and mounted read-only. Use the provider
package's documented options for its API base, mode, timeout, and routing.
The provider is opt-in, and provider-private record content can be sent when
the runtime is configured with a provider and credentials.

The `describe@1` tool can use its own `TROVE_DESCRIBE_API_KEY` or
`TROVE_DESCRIBE_API_KEY_FILE` credential. Set `TROVE_DESCRIBE_MODEL` to a
supported multi-modal model to enable describe.

The Compose deployment defaults each describe credential variable to the
matching decision credential variable. When both describe variables resolve,
`TROVE_DESCRIBE_API_KEY` takes precedence.
Describe sends the original HEIC, image, or video file directly to the
configured vision model. It does not require Pillow or ffmpeg preprocessing.
The describe tool image is built with:

```bash
docker build \
  --build-arg TROVE_CORE_IMAGE=trove-core:local \
  -f deploy/tool-images/Dockerfile.describe \
  -t trove-describe:local .
```

Changing the describe model does not invalidate older claims. Bump the tool
version before changing the model or prompt when re-description is required.

The `embed@1` tool uses record attributes and text from earlier tools. It
embeds no raw media. Set `TROVE_EMBED_MODEL` to a text embedding model.

The tool accepts `TROVE_EMBED_API_KEY` or `TROVE_EMBED_API_KEY_FILE`.
Compose defaults both variables to the matching decision credential variables.
The direct embed API key takes precedence over the embed key file.

The embed tool image is built with:

```bash
docker build \
  --build-arg TROVE_CORE_IMAGE=trove-core:local \
  -f deploy/tool-images/Dockerfile.embed \
  -t trove-embed:local .
```

Changing `TROVE_EMBED_MODEL` changes the options identity. `run_tools` writes
a new envelope and vector blob instead of reusing vectors from another model.

## Search index

The `trove` process keeps a SQLite and sqlite-vec index of `embed@1` outputs.
It runs as the `search` plugin inside the same container. There is no second
service. It does not write to Perkeep.

The plugin is inert unless `TROVE_EMBED_MODEL` is set, so the `full` image
starts normally for people who do not use embeddings. The `core` image does not
install the plugin. The `full` image installs it with `--all-packages`.
Compose sets `TROVE_SEARCH_DB` to `/var/lib/trove/search.sqlite3`.

A record enters the index after decisions finish it, which is after all its
`trove-output-embed` claims exist. The plugin does not wait for a timer. If the
record changes later, the index updates on the next resync (at most 60 seconds).
A capture that you hide leaves the index. This holds across a restart too.

The `trove-search-data` volume holds only the index. It is disposable and is not
part of the Perkeep backup. `restore.sh` runs `down --volumes`, which also
deletes this volume. The index then refills on the next start.

To rebuild the index, stop `trove`, delete `search.sqlite3`, and start `trove`.
An empty database holds no refs, so the first resync fills it from Perkeep:

```bash
docker compose -f deploy/perkeep/compose.yaml stop trove
docker compose -f deploy/perkeep/compose.yaml run --rm --no-deps trove \
  rm -f /var/lib/trove/search.sqlite3 /var/lib/trove/search.sqlite3-wal /var/lib/trove/search.sqlite3-shm
docker compose -f deploy/perkeep/compose.yaml up -d trove
```

A change of `TROVE_EMBED_MODEL` resets the index when the container starts. A
change of embedding dimension resets it and logs `restart to refill`.

The index uses the records that decisions finished under `trove-decisions@1`.
With no decision model configured, decisions use `trove-core@1` and run no
tools, so the index stays empty.

The volume is a named volume, so it keeps the owner that the image sets. If you
replace it with a bind mount, make the directory writable by uid 1990.

The index holds the text of each record's sources (title, notes, URL and the
text of tool outputs such as OCR and descriptions) for keyword search, as well
as the vectors. The file is mode `0600`, like the rest of the volume, and holds
a copy of that text. Search and the MCP server are described below.

## Feed

The `full` image serves a feed-style web app at `/trove/feed/`, on the same
origin as Perkeep. It is on by default. Its files hold no archive data and load
without a password. The app calls Perkeep from your browser, and Perkeep asks
for the owner password. The `core` image has no feed, so `/trove/` answers 502.

The app is early work. See
[its README](../../packages/trove-feed/web/README.md) to develop it.

### Feed handlers

A handler says how the feed shows one kind of record. See
[the handler contract](../../packages/trove-feed/HANDLERS.md) and
[the examples](../../packages/trove-feed/examples/handlers). To install your own,
add the override file and name the folder by its absolute path:

```bash
export TROVE_FEED_HANDLERS_DIR=/path/to/handlers
docker compose -f deploy/perkeep/compose.yaml -f deploy/perkeep/compose.handlers.yaml up -d
```

- Handler files load without sign-in. They must hold nothing private.
- A handler runs with full access to the archive. Install only files you trust.
- The files are read once. After a change, run `restart trove`.
- Only `.js`, `.json`, `.css`, `.svg`, `.png` and `.woff2` files of up to 2 MiB
  are served. Names use letters, digits, `.`, `_` and `-`, and do not start with
  a dot.
- The folder must be readable by uid 1990, the `trove` user.

## MCP server

The `search` plugin can serve the index to MCP clients over HTTP, from inside
the `trove` container. There is no second service. It offers four tools:

| Tool | What it does |
| --- | --- |
| `search` | Keyword (`lexical`), meaning (`semantic`) or `hybrid` search. Up to 20 hits. |
| `get_record` | Live metadata and derived output refs for one record. |
| `get_context` | The bounded indexed text of one record, by source. |
| `find_similar` | Records whose indexed text is nearest to one record's. |

Every hit is live Perkeep state. Before it returns a hit, the server asks
Perkeep whether the record is still finished, and whether the embed and output
claims behind the hit still exist. A hidden or deleted record never appears, and
a Perkeep failure is an error, not an answer from the index alone.

**It is off by default.** It starts only when `TROVE_EMBED_MODEL` is set and the
owner supplies a token of at least 32 characters. Otherwise `/trove/mcp` does
not exist. The repository creates no token. Make one yourself and keep it secret:

```bash
umask 077
openssl rand -hex 32 > trove-mcp-token
sudo chown 1990:1990 trove-mcp-token
```

The file must be readable by uid 1990, the `trove` user. Then add the override
file. It mounts the token as a secret and publishes the port on loopback:

```bash
export TROVE_MCP_TOKEN_PATH="$PWD/trove-mcp-token"
docker compose -f deploy/perkeep/compose.yaml -f deploy/perkeep/compose.mcp.yaml up -d
```

`trove-http` is one server for all Trove apps. Each app has its own path from
`/trove`, and `/trove/mcp` belongs to MCP alone. Another app, for example one at
`/trove/feed`, sits beside it and not under it. `TROVE_HTTP_BIND` sets the server's
address inside the container (`0.0.0.0:3180`).

MCP is at `/trove/mcp` on the same address as Perkeep, so the `tailscale serve`
route above already reaches it from your other devices. On the host it also
answers on `127.0.0.1:3180` (`TROVE_MCP_PORT` changes that port).

Never use `tailscale funnel`. Add the server to a client that accepts a static
`Authorization` header. For Claude Code:

```bash
claude mcp add --transport http trove \
  https://<host>.<tailnet>.ts.net/trove/mcp \
  --header "Authorization: Bearer $(cat trove-mcp-token)"
```

A client that can only sign in with OAuth cannot use this server.

What MCP checks and bounds:

- MCP has one endpoint, `POST /trove/mcp`. It needs `Authorization: Bearer <token>`.
  A request with an `Origin` header is refused unless the origin is in
  `TROVE_MCP_ALLOWED_ORIGINS` (a comma list, empty by default).
- Tool inputs are strict. A record ref must be a full `sha224-` ref. A result has
  at most 20 hits, a response at most 64 KiB, and a call at most 30 seconds.
  MCP allows 30 calls in 10 seconds. The shared server allows 32 connections.
- It logs one JSON line per call (tool, mode, query length, count, time). It
  never logs the query, the results or the token. Use `docker compose logs trove`.
- The container can also be reached by `perkeep` and `proxy` on the private
  network. The token is the only guard there, so keep it secret.

Know these limits:

- `hybrid` and `semantic` send each query to the embedding provider.
- Text in a result comes from captured content. A client model must treat it as
  data and not as instructions.
- Search covers the title, notes and URL of a record and the text of its
  outputs. File names and MIME types are not indexed. Every result has the
  modality `text`: image content is found through its `describe` and `ocr` text.
- Lexical matches have no character offsets. Semantic matches carry the offsets
  of the chunk that `embed` read.
- To rotate the token, change the file and restart `trove`.
- `reindex_status`, `rebuild_index` and `correct_result` are not offered. To
  rebuild, delete the database file as described above.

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

Run from the repository root:

```bash
deploy/perkeep/backup.sh --output /safe/location/perkeep.tar.gz
```

The script stops every service in the Perkeep Compose project, then uses a
read-only one-shot container to archive the complete named volume. The archive
holds blobs, the index, owner password, client configuration and private
signing key. It is created with mode `0600`.

Treat the unencrypted tar as secret state. It must not enter source control,
logs, shared directories or ordinary cloud backups. Produce an encrypted copy
before it leaves trusted host storage. For example, with GPG in a recipient
encrypted mode:

```bash
gpg --encrypt --recipient your-key-id /safe/location/perkeep.tar.gz
chmod 0600 /safe/location/perkeep.tar.gz.gpg
shred -u /safe/location/perkeep.tar.gz
```

Use age or a managed encrypted storage volume if GPG is not installed. The
requirement is authenticated host-side encryption of the complete archive,
not only of the database or blob directory.

Do not use `docker cp` or copy the volume while Perkeep is running. Backup
material must remain readable only by the operator's backup account.

## Retention and ownership

The Perkeep archive administrator is accountable for backup creation,
encryption, retention, access, deletion and restore tests. No application
process holds or rotates these credentials.

Use a 7-daily / 4-weekly / 12-monthly rotation unless a stronger local policy
exists. Record the policy and the exact encrypted backup location outside
backup material. Remove superseded copies, their plaintext originals and
shredded staging files together. A retained backup may preserve bytes that
normal logical deletion removes from live storage.

Run a restore drill quarterly and after a Perkeep or Compose sidecar change.
The exact automated container drill is
`deploy/perkeep/test_sidecar.py::test_stopped_full_volume_restore_preserves_state`.

## Clean restore

Restore must use a stopped, clean volume. The command refuses unless the
operator explicitly confirms that it will delete the existing archive.

```bash
deploy/perkeep/restore.sh \
  --archive /safe/location/perkeep.tar.gz \
  --confirm-clean-restore
docker compose -f deploy/perkeep/compose.yaml up --detach --wait
```

The restore script deletes the Compose project containers and named volume,
creates the volume again, and extracts the archive. Then start Perkeep and
verify these items before resume of Trove or any capture writer:

1. The owner password in `.config/perkeep/owner-password` still authenticates.
2. `.config/perkeep/client-config.json` and `identity-secring.gpg` keep the
   same signing identity.
3. A known blob can be downloaded byte-for-byte.
4. A known permanode, file content, title, and claims are visible.
5. Search finds the known permanode and a newly signed claim still verifies.
6. A new signed claim is accepted by the signing handler.

Resume only after all checks pass. If they fail, stop the stack and keep the
new volume out of normal service. Diagnose from a copy of the archive and
volume; do not start old and restored writers together.

## Delete everything

```bash
docker compose -f deploy/perkeep/compose.yaml down --volumes
```

This deletes the archive, the password and the signing key. You cannot undo it.

## Test

```bash
TROVE_TEST_PERKEEP=1 uv run --all-extras pytest packages/trove-perkeep/tests/test_perkeep_contract.py
```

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
